"""
orchestrator.py — Orchestriert die fünf Agenten und koordiniert die Pipeline.

Pipeline-Logik (A → B → Kraken-Re-Run → C → D):
  Phase 1  Agent A (VLM only) → liefert erste Transkription
  Phase 2  Agent B → Quellenbeschreibung + Modellvorschlag
  Phase 3  Kraken-Re-Run mit Agent-B-gesteurter Modellwahl
  Phase 4  Agent C → Entities
  Phase 5  Agent D (optional)

Die Kraken-Pfade (Path 2 + Path 3) werden also NACH Agent B
neu ausgefuehrt, mit dem besten Modell gemaess model_selector.
"""

import json
import re
from pathlib import Path
from typing import Optional

from loguru import logger

import config
import ensemble_coverage
from eval.metrics import cer
from agents import (
    text_recognition as agent_a,
    source_description as agent_b,
    entity_agent as agent_c,
    corpus_analysis as agent_d,
    meta_agent as agent_e,
)
from knowledge_hub import hub

# Optional two-pronged HTR (requires agent_a package)
try:
    from agent_a import transcribe_dual, DualTranscriptionResult
    from agent_a.kraken_client import KrakenHTTPClient, KrakenClientError
    from agent_a.model_selector import select_kraken_model, select_best, SourceCriteria, RecognitionResult
    from agent_a.reconcile import reconcile
    from agent_a.models import (refresh_kraken_registry, KRAKEN_MODELS_LIVE,
                               refresh_vlm_registry, VLM_GATEWAY_MODELS_LIVE)
    DUAL_AVAILABLE = True
except ImportError:
    DUAL_AVAILABLE = False
    DualTranscriptionResult = None
    refresh_kraken_registry = None
    KRAKEN_MODELS_LIVE = None
    refresh_vlm_registry = None
    VLM_GATEWAY_MODELS_LIVE = None

# Result-Pipeline
PipelineResult = dict


class PipelineContext:
    """Sammelt Ergebnisse über alle Agenten hinweg."""

    def __init__(self, doc_id: str):
        self.doc_id = doc_id
        self.transcription: str = ""
        self.description: dict = {}
        self.entities: dict = {}
        self.errors: list = []
        self.a_meta: dict = {}
        self.source_url: Optional[str] = None   # link back to the source (#208)
        self.dual_result: Optional[DualTranscriptionResult] = None
        self.recognitions: list[RecognitionResult] = []       # all OCR candidates (#234)
        self.collection: str = ""   # the holding, for the catalogue partition (#383)

    def to_json(self) -> dict:
        base = {
            "doc_id": self.doc_id,
            "transcription": self.transcription,
            "description": self.description,
            "entities": self.entities,
            "errors": self.errors,
        }
        if self.a_meta:
            base["a_meta"] = self.a_meta
        if self.source_url:
            base["source_url"] = self.source_url
        if self.collection:
            base["collection"] = self.collection
        base["recognitions"] = [
            {
                "engine": r.engine,
                "model_id": r.model_id,
                "text": r.text,
                "confidence": r.confidence,
                "error": r.error,
                "timing_ms": r.timing_ms,
                "segmented_by": r.segmented_by,
            }
            for r in self.recognitions
        ]
        return base


def _derive_source_url(fp: Path, explicit: Optional[str] = None) -> Optional[str]:
    """Source-image URL for a doc (#208): an explicit override, else derived from
    ``config.SOURCE_URL_BASE`` + filename. None when no base is configured."""
    if explicit:
        return explicit
    base = getattr(config, "SOURCE_URL_BASE", "")
    return f"{base}/{fp.name}" if base else None


# ── Phase 3: kraken re-run with Agent B model selection ──────────────────────

def _rerun_kraken_with_model_selection(
    image_path: Path,
    source_description: str,
    lang: str = "de",
    source_json: Optional[dict] = None,
) -> dict:
    """
    Phase-3-Step: Bild + Agent-B-Beschreibung → kraken-Modellauswahl → Remote OCR.

    Returns a dict with kraken_transcription, party_transcription,
    kraken_model, party_model, and any errors.
    """
    logger.info("[Orchestrator] Phase 3: kraken re-run with Agent B model selection")

    result = {
        "kraken_transcription": "",
        "party_transcription": "",
        "kraken_model": None,
        "party_model": None,
        "error_kraken": "",
        "error_party": "",
    }

    # Select best kraken model using Agent B description.
    # NOTE: select_kraken_model returns a list[ModelMatch] (each has .model,
    # .score, .matched_on). The old code called select_best_kraken_model (which
    # returns a single KrakenModel|None) and indexed it as a list → TypeError.
    criteria = SourceCriteria.from_agent_b_and_json(source_description, source_json)
    best_matches = select_kraken_model(criteria, top_k=3)
    if best_matches:
        top = best_matches[0]
        kraken_model = top.model
        logger.info(
            f"[Phase 3] Best kraken model: {kraken_model.name} "
            f"(score={top.score:.2f}) — matched: {', '.join(top.matched_on)}"
        )
        result["kraken_model"] = kraken_model
    else:
        logger.warning("[Phase 3] No model match from Agent B description, using lang fallback")
        from agent_a import models as kraken_models
        kraken_model = kraken_models.kraken_model_for_lang(lang)

    # Run kraken via remote service
    if kraken_model:
        try:
            with KrakenHTTPClient() as client:
                ocr_result = client.transcribe(
                    image=image_path,
                    model=kraken_model.model_id,
                    seg_mode="baseline",
                )
            result["kraken_transcription"] = ocr_result.text
            logger.info(
                f"[Phase 3] kraken OCR done: {len(ocr_result.text)} chars, "
                f"conf={ocr_result.confidence:.2f}"
            )
        except KrakenClientError as e:
            result["error_kraken"] = str(e)
            logger.warning(f"[Phase 3] kraken service error: {e}")
        except Exception as e:
            result["error_kraken"] = str(e)
            logger.warning(f"[Phase 3] kraken error: {e}")

    # Party/PARY only as the fallback for an empty kraken reading (#945)
    if result["kraken_transcription"].strip():
        return result
    try:
        from agent_a.pary_ocr import party_transcribe, _party_available
        if _party_available():
            party_text, _ = party_transcribe(image_path)
            result["party_transcription"] = party_text
    except Exception as e:
        result["error_party"] = str(e)
        logger.warning(f"[Phase 3] Party/PARY error: {e}")

    return result


def _emit(on_phase, doc_id: str, phase: str, agent: str, *, status: str = "done",
          output=None, decision: str = "", error: str = "") -> None:
    """Emit one PhaseEvent for a pipeline step (#288).

    Best-effort by construction: a broken callback (or a snippet of some exotic
    object) must NEVER break the pipeline — the whole point is observability, not
    a new failure mode. ``output`` is rendered with progress.snippet (V-1, #287) so
    the excerpt is a short, safe preview (first 3 lines / first 3 entries).
    """
    try:
        from runstate import PhaseEvent
        excerpt = ""
        if output is not None:
            try:
                from progress import snippet
                excerpt = snippet(output)
            except Exception:                       # pragma: no cover — defensive
                excerpt = str(output)[:200]
        ev = PhaseEvent(doc_id=doc_id, phase=phase, agent=agent, status=status,
                        excerpt=excerpt, decision=decision, error=error or "")
        (on_phase or _log_phase)(ev)
    except Exception as e:                          # pragma: no cover — defensive
        logger.warning(f"[Orchestrator] phase emit failed ({phase}): {e}")


def _log_phase(ev) -> None:
    """Default sink: log the event (unchanged behaviour when no on_phase given)."""
    if ev.status == "error":
        logger.warning(f"[phase] {ev.doc_id}/{ev.phase} ({ev.agent}) ERROR: {ev.error}")
    else:
        logger.info(f"[phase] {ev.doc_id}/{ev.phase} ({ev.agent}) — "
                    f"{ev.decision or ev.excerpt[:80]}")


# Extensions chat_vision can actually read. A PDF is deliberately NOT here: `fp`
# may be a PDF, and handing that path to a vision model fails — so Agent B is given
# an image only when one really exists (#320).
_VISION_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp", ".gif"}


def run_find_passages(query: str, entity_type: str = "",
                      bestand: str = "", top_k: int = 10) -> dict:
    """Search the passage index. The retrieval half of Scholar-in-the-Loop (#397).

    Lives here because `agent_tools` resolves every tool as an attribute of this
    module, so a registry entry needs a function here rather than a second
    resolution rule. Thin on purpose: the work is in `passage_find`, which the
    Discord command calls directly.

    Returns plain data — the NL orchestrator feeds a tool result back to a
    model, and a `Hit` object would arrive as a repr.
    """
    import passage_find

    found = passage_find.find(query, entity_type=entity_type or None,
                              bestand=bestand or None, top_k=top_k)
    return {
        "query": query,
        "scope": found.scope(),
        "total": len(found.hits),
        "indexed": found.indexed,
        "candidates": found.candidates,
        "why_empty": found.why_empty() if not found.hits else "",
        "passages": [
            {
                "doc_id": h.passage.get("doc_id"),
                "bestand": h.passage.get("bestand"),
                "entity_type": h.passage.get("entity_type"),
                "normalised": h.passage.get("normalised"),
                "context": h.passage.get("context"),
                "char_start": h.passage.get("char_start"),
                "char_end": h.passage.get("char_end"),
                "score": round(h.score, 4),
                "scored_by": h.scored_by,
                "url": passage_find.catalogue_url(
                    str(h.passage.get("doc_id") or ""),
                    anchor=passage_find.anchor_for(h.passage)),
            }
            for h in found.hits[:top_k]
        ],
    }


def run_ask(question: str, bestand: str = "", year_from: int = 0,
            year_to: int = 0, publish: bool = False) -> dict:
    """Agent F: answer a question from evidence (#812).

    Here for the same reason as `run_find_passages`: `agent_tools` resolves
    every tool on this module. The work is in `agents.argument_agent`. Returns
    plain data — the claims with their checked quotes, what is missing, and
    where the answer was written — because a tool result goes back to a model.
    """
    from agents import argument_agent as af

    done = af.answer(question, bestand=bestand or None,
                     year_from=year_from or None, year_to=year_to or None,
                     publish=publish)
    res = done.result
    return {
        "question_id": res.question_id,
        "complete": res.complete,
        "claims": [{"claim": c.text,
                    "evidence": [b.evidence_id for b in c.bindings if b.ok]}
                   for c in res.claims],
        "rejected_claims": len(res.rejected_claims),
        "evidence_found": len(res.pool),
        "evidence_shown": len(res.sampled),
        "calls": len(res.audit.calls),
        "tokens": res.audit.tokens,
        "stopped_because": res.audit.stopped_because,
        "written_to": str(done.local_dir),
        "page_url": done.page_url,
        "not_published": done.not_published,
    }


def _describe_cached(doc_id: str, transcription: str, pages, image_path,
                     on_phase=None, page_roles=None) -> dict:
    """Agent B's description, reused when these exact page images were described
    before (#387).

    The cache key is the image bytes, not the doc_id or the run: the description is
    a property of the source. Two runs of the same pages then hand pass-2 model
    selection the same criteria, which is what makes any before/after comparison
    possible — three runs of saa-0428 otherwise produced three different script
    families and three different winning model pools (#379).

    A cached description is a cached mistake too, so a miss is always safe and
    invalidation is explicit (Gate-1 correction, reprocess); see description_cache.
    """
    import description_cache as dc
    import reference_pins

    shown = image_path if isinstance(image_path, (list, tuple)) else ()
    key = dc.content_key(pages, shown=shown)
    hit = dc.load(key)
    if hit:
        logger.info(f"[Orchestrator] Phase 2: description reused (cache {key[:8]})")
        _emit(on_phase, doc_id, "agent_b", "B",
              output=hit.get("source_json"),
              decision=f"description reused (cache {key[:8]})")
        # After the cache, not in it: the collection grows with every pin (#776).
        reference_pins.attach(hit, image_path)
        return hit

    extra = {"page_roles": page_roles} if page_roles else {}
    desc = agent_b.describe(doc_id=doc_id, transcription=transcription,
                            image_path=image_path,
                            page_count=len(pages) if pages else None, **extra)
    if desc:
        dc.store(key, desc)
        reference_pins.attach(desc, image_path)
    return desc


def _hand_hint(doc_id: str, pages, description, on_phase=None) -> Optional[dict]:
    """The hand-consistency hypothesis for a multi-page order (#777): measured
    after Agent B, written to ``<doc>_hand.json``, and added to ``source_json``
    as the computed element ``Schriftverlauf`` when it fires. Off by config;
    never fatal."""
    if not getattr(config, "HAND_CONSISTENCY_HINT", False):
        return None
    try:
        import hand_consistency as hc
        from dataclasses import asdict
        if len(pages) < hc.HINT_MIN_PAGES:
            return None
        rep, skipped, hint = hc.describe_volume(pages)
        out = config.OUTPUTS_DIR / f"{doc_id}_hand.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({**asdict(rep), "skipped": skipped, "hint": hint},
                                  ensure_ascii=False), encoding="utf-8")
        if hint and isinstance(description, dict):
            sj = description.get("source_json")
            if isinstance(sj, dict):
                sj[hc.HINT_ELEMENT] = hint
        _emit(on_phase, doc_id, "hand_consistency", "B",
              output=hint["wert"] if hint else None,
              decision=(f"{len(rep.pages)} pages, hypothesis" if hint
                        else f"{len(rep.pages)} pages, no hypothesis"))
        return hint
    except Exception as e:  # noqa: BLE001 — a measurement that fails is not a failed run
        logger.warning(f"[Orchestrator] hand consistency skipped ({doc_id}): {e}")
        return None


def _vision_image_path(img, fp):
    """The image to hand Agent B on a single-doc run, or ``None``.

    The old guard was ``str(img) if img != fp else None`` — "withhold the image
    whenever the file IS the image", which is precisely the /run case. So Agent B
    ran text-only on every single-doc run, and when Phase 1 produced a `uuuu`
    repetition-collapse it took the honest #276 refusal instead of looking at the
    page. The image-only path (#301) and "send the image" (#308) could never fire,
    even though the page was sitting right there in ``fp``.

    Withholding is now driven by whether we have a readable image at all, not by
    where the path came from.
    """
    try:
        candidate = Path(img)
    except TypeError:                                   # pragma: no cover — defensive
        return None
    if candidate.suffix.lower() not in _VISION_EXTS:
        return None                                     # PDF or unknown container
    if not candidate.exists():
        return None
    return str(candidate)


def run_full_pipeline(
    file_path: str | Path,
    image_path: Optional[str | Path] = None,
    run_agent_d: bool = False,
    use_dual_htr: bool = False,
    source_description: Optional[str] = None,
    lang: str = "de",
    source_url: Optional[str] = None,
    on_phase=None,
    publish: bool = True,
    collection: str = "",
) -> PipelineResult:
    """
    Führt A → B → Kraken-Re-Run → C (→ D) Pipeline aus.

    ``collection`` names the holding this document belongs to (#383). The
    batch runner passes the folder it was pointed at; a single ``/run`` has
    none. It is written to the RunState and to ``pipeline.json`` so the output
    catalogue can partition by holding instead of by publication year.

    Zwei-Phasen-Agent-A-Logik:
      1. VLM-only erste Transkription ( fuer Agent B )
      2. Kraken-Re-Run nach Agent B mit modellbasierter Auswahl

    Args:
        file_path:           Pfad zum Dokument (Bild oder PDF)
        image_path:          Expliziter Bildpfad (optional)
        run_agent_d:         Agent D (Corpus) anschliessend
        use_dual_htr:        Wenn True: VLM + Kraken in Phase 1
        source_description:  Optionaler Agent-B-Description-String
        lang:                Sprache/Skriftskode (de, la, fr, ...)
        source_url:          Link back to the source image (#208); else derived
                             from config.SOURCE_URL_BASE.
    """
    fp = Path(file_path)
    doc_id = fp.stem
    img = Path(image_path) if image_path else fp
    ctx = PipelineContext(doc_id)
    ctx.source_url = _derive_source_url(fp, source_url)
    ctx.collection = collection or ""

    logger.info(f"[Orchestrator] Starte Pipeline: {doc_id}")

    # ── Populate live kraken registry from ATR gateway ───────────────────────
    # Single source of truth: gateway's GET /models.  Local KRAKEN_MODELS
    # table is the offline fallback.  Errors here are non-fatal — the static
    # table keeps the pipeline running even if the gateway is unreachable.
    if DUAL_AVAILABLE and refresh_kraken_registry:
        try:
            with KrakenHTTPClient() as client:
                refresh_kraken_registry(client)
                # Same response, second registry: the gateway's vllm rows
                # used to be filtered out here and collected nowhere, so
                # seven served VLMs had no representation on this side
                # (#540). Registered, not selected — plan_models still
                # emits one VLM pick and it is the GPUStack one (#539).
                if refresh_vlm_registry:
                    refresh_vlm_registry(client)
            logger.info(
                f"[Phase 0] Live kraken registry populated: "
                f"{len(KRAKEN_MODELS_LIVE)} models from gateway"
            )
            if VLM_GATEWAY_MODELS_LIVE:
                logger.info(
                    f"[Phase 0] Gateway VLMs registered (not yet selected): "
                    f"{len(VLM_GATEWAY_MODELS_LIVE)} — "
                    f"{', '.join(sorted(VLM_GATEWAY_MODELS_LIVE))}"
                )
        except KrakenClientError as e:
            logger.warning(f"[Phase 0] Could not reach ATR gateway for live "
                           f"registry — using static table: {e}")

    # ════════════════════════════════════════════════════════════════════════
    # PHASE 1: Agent A — VLM-only erste Transkription ( fuer Agent B )
    # ════════════════════════════════════════════════════════════════════════
    # #320: the single-doc path used transcribe_dual (VLM + kraken + party) while
    # the grouped path ran the multi-engine ensemble, so /run got no TrOCR, no #300
    # no-merge band and no #299 criteria re-run — every recognition-quality fix from
    # #298 reached grouped orders and not /run, which still produced uuuu garbage on
    # a page the grouped path reads correctly. Same machinery for both now.
    # OFF → the original behaviour, byte-identical.
    use_ensemble = getattr(config, "ENABLE_ENSEMBLE_HTR", False) and DUAL_AVAILABLE
    p1_criteria = None
    if use_ensemble:
        try:
            from agent_a.model_selector import SourceCriteria
            p1_criteria = SourceCriteria()   # blind: no description exists yet
        except Exception as e:
            logger.warning(f"[Orchestrator] ensemble disabled (criteria init failed): {e}")
            use_ensemble = False

    try:
        if use_ensemble:
            _emit_model_select(on_phase, doc_id, p1_criteria,
                               label="blind (no description yet)")
            parts, scores = _ensemble_pass([img], p1_criteria, ctx, doc_id, on_phase,
                                           label="pass 1", page_headers=False)
            ctx.transcription = "\n\n".join(parts).strip()
            qa = round(sum(scores) / len(scores), 2) if scores else 0.0
            ctx.a_meta = {"qa_score": qa, "source": "single-ensemble"}
            logger.info(f"[Orchestrator] Phase 1 (ensemble) fertig — "
                        f"{len(ctx.transcription)} chars, QA {qa:.2f}")
            try:
                from runstate import RunState, DONE
                state = RunState.load_or_new(doc_id)
                state.stage_status["vlm"] = DONE
                state.artifacts["transcription"] = ctx.transcription
                state.artifacts["a_meta"] = ctx.a_meta
                if ctx.recognitions:
                    state.artifacts["recognitions"] = ctx.recognitions
                state.save()
            except Exception as e2:
                logger.warning(f"[Orchestrator] Phase 1 RunState persist skipped: {e2}")
        elif use_dual_htr and DUAL_AVAILABLE:
            # Phase 1: nur VLM-Pfad (ohne kraken — das kommt in Phase 3)
            logger.info("[Orchestrator] Phase 1: VLM-only HTR (preliminary for Agent B)")
            dual = transcribe_dual(
                img,
                source_description=source_description,
                lang=lang,
                run_vlm=True,
                run_kraken=False,   # ← Phase 3!
                run_party=False,    # ← Phase 3!
                run_hf=False,
            )
            ctx.dual_result = dual
            ctx.transcription = dual.vlm_transcription
            ctx.a_meta = dual.to_dict()
            ctx.recognitions = list(dual.recognitions)
            logger.info(
                f"[Orchestrator] Phase 1 (VLM) fertig — "
                f"{len(ctx.transcription)} chars, score={dual.vlm_score:.2f}"
            )
        else:
            a_result = agent_a.process_file(img)
            ctx.transcription = a_result.get("transcription", "")
            ctx.a_meta = a_result
            logger.info(
                f"[Orchestrator] Agent A fertig "
                f"(QA: {a_result.get('qa_score', 0):.2f})"
            )
            try:
                from runstate import RunState, DONE, ERROR
                state = RunState.load_or_new(doc_id)
                state.stage_status["vlm"] = DONE
                state.artifacts["transcription"] = ctx.transcription
                state.artifacts["a_meta"] = ctx.a_meta
                if ctx.recognitions:
                    state.artifacts["recognitions"] = ctx.recognitions
                state.save()
            except Exception as e2:
                logger.warning(f"[Orchestrator] Phase 1 RunState persist skipped: {e2}")
        _emit(on_phase, doc_id, "vlm", "A", output=ctx.transcription,
              decision=f"qa={ctx.a_meta.get('qa_score', 0)} "
                       f"{len(ctx.transcription)} chars")
    except Exception as e:
        logger.error(f"[Orchestrator] Phase 1 (Agent A) fehlgeschlagen: {e}")
        ctx.errors.append({"agent": "A", "phase": 1, "error": str(e)})
        _emit(on_phase, doc_id, "vlm", "A", status="error", error=str(e))
        try:
            from runstate import RunState, DONE, ERROR
            state = RunState.load_or_new(doc_id)
            state.stage_status["vlm"] = ERROR
            state.save()
        except Exception:
            pass

    # #226: preserve the inputs a later isolated re-run (reprocess) needs — the
    # pure VLM transcription (before Phase 3 reconciles ctx.transcription) and the
    # source image path — so reprocess(fields=["script"]) can re-run kraken+reconcile.
    try:
        from runstate import RunState
        state = RunState.load_or_new(doc_id)
        if ctx.transcription:
            state.artifacts["vlm_transcription"] = ctx.transcription
        state.artifacts["image_path"] = str(img)
        state.save()
    except Exception as e:
        logger.warning(f"[Orchestrator] reprocess-input persist skipped ({doc_id}): {e}")

    # ════════════════════════════════════════════════════════════════════════
    # PHASE 2: Agent B — Quellenbeschreibung + Modellvorschlag
    # ════════════════════════════════════════════════════════════════════════
    if ctx.transcription:
        try:
            ctx.description = _describe_cached(
                doc_id, ctx.transcription, [img],
                _vision_image_path(img, fp), on_phase)
            logger.info("[Orchestrator] Phase 2 (Agent B) fertig")
            _emit(on_phase, doc_id, "agent_b", "B",
                  output=(ctx.description or {}).get("source_json"),
                  decision=(ctx.description or {}).get("source_description", "")[:80])
            try:
                from runstate import RunState, DONE, ERROR
                state = RunState.load_or_new(doc_id)
                state.stage_status["agent_b"] = DONE
                state.artifacts["description"] = ctx.description
                state.save()
            except Exception as e2:
                logger.warning(f"[Orchestrator] Phase 2 RunState persist skipped: {e2}")
        except Exception as e:
            logger.error(f"[Orchestrator] Phase 2 (Agent B) fehlgeschlagen: {e}")
            ctx.errors.append({"agent": "B", "error": str(e)})
            _emit(on_phase, doc_id, "agent_b", "B", status="error", error=str(e))

    # ════════════════════════════════════════════════════════════════════════
    # PHASE 3: kraken-Re-Run mit Agent-B-gestuerter Modellwahl
    # Nur wenn das kraken/dual-HTR-Paket verfügbar ist (sonst ist
    # select_best_kraken_model nicht importiert → NameError).
    # ════════════════════════════════════════════════════════════════════════
    if use_ensemble:
        # The ensemble's own Phase 3 (#299) — same helper the grouped path uses, so
        # the two cannot drift apart.
        ctx.transcription, _ = _criteria_rerun(
            [img], ctx, doc_id, on_phase,
            avg_qa=float(ctx.a_meta.get("qa_score", 0.0) or 0.0),
            source_tag="single-ensemble-criteria", page_headers=False)
    elif DUAL_AVAILABLE and ctx.transcription and ctx.description:
        try:
            source_desc_text = ctx.description.get("source_description", "")
            src_json = ctx.description.get("source_json")
            if source_desc_text or src_json:
                # ── Phase 3: transcribe_dual with kraken; party only if kraken is empty (#945)
                dual_p3 = transcribe_dual(
                    img,
                    source_description=source_desc_text,
                    lang=lang,
                    run_vlm=False,   # VLM already done in Phase 1
                    run_kraken=True,
                    run_party=True,
                    run_hf=False,
                    use_llm_reconcile=True,
                )
                for rec in dual_p3.recognitions:
                    if rec not in ctx.recognitions:
                        ctx.recognitions.append(rec)
                _selected = next((r for r in dual_p3.recognitions
                                  if (r.engine or "") == "kraken"), None)
                if _selected is not None:
                    _conf = getattr(_selected, "confidence", None)
                    _emit(on_phase, doc_id, "model_select", "A",
                          output=f"{_selected.engine}/{_selected.model_id}",
                          decision=f"model={_selected.model_id}"
                                   + (f", confidence={_conf:.2f}" if _conf is not None else ""))
                _emit(on_phase, doc_id, "kraken", "A",
                      output=[f"{r.engine}/{r.model_id}: {len(r.text or '')} chars"
                              + (f" — {r.error}" if r.error else "")
                              for r in dual_p3.recognitions],
                      decision=f"{len(dual_p3.recognitions)} candidate(s)")

                # ── Phase 3 fusion or 2-way reconcile ────────────────────────
                # When ENABLE_MULTI_ENGINE_FUSION is on, feed ALL candidates
                # (VLM + kraken + TrOCR + PARTY + any others) into fusion.fuse():
                #   • alignment on the longest candidate (pivot)
                #   • majority-vote per position
                #   • LLM arbitration scoped to disagreement slots only
                # An "agreement gate" short-circuits the LLM when max pairwise
                # CER between candidates is below FUSION_AGREEMENT_CER_THRESHOLD
                # (cost control; consensus is taken directly).
                # When fusion is off, behaviour is byte-identical to the old
                # 2-way reconcile (VLM vs kraken).
                _do_fuse = config.ENABLE_MULTI_ENGINE_FUSION and len(ctx.recognitions) >= 2
                if _do_fuse:
                    from fusion import fuse as _fusion_fuse
                    # Agreement gate: compute max pairwise CER; if low, skip LLM arb.
                    from eval.metrics import cer as _cer
                    _cands = [(r.engine or "?", r.text or "") for r in ctx.recognitions if r.text]
                    _pairwise_cers = [
                        _cer(a, b, ignore_case=False, ignore_whitespace=False,
                             ignore_punctuation=False)
                        for _, a in _cands
                        for _, b in _cands
                        if a != b
                    ]
                    _max_cer = max(_pairwise_cers) if _pairwise_cers else 1.0
                    _skip_llm = _max_cer < config.FUSION_AGREEMENT_CER_THRESHOLD
                    if _skip_llm:
                        logger.info(
                            f"[Orchestrator] Phase 3: agreement gate (CER={_max_cer:.2%} "
                            f"< {config.FUSION_AGREEMENT_CER_THRESHOLD:.2%}); "
                            f"taking consensus without LLM arbitration"
                        )
                    _fuse_result = _fusion_fuse(
                        ctx.recognitions,
                        llm_fn=None,          # deterministic if LLM skipped
                        strategy=config.FUSION_STRATEGY,
                        scorer=_veto_scorer_for(ctx, image_path),
                    )
                    ctx.transcription = _fuse_result.text
                    ctx.a_meta["fusion_strategy"] = _fuse_result.strategy
                    ctx.a_meta["fusion_arbitrated"] = _fuse_result.arbitrated
                    # #491 L3: which candidates the cell's scorer kept out of the
                    # vote, and every candidate's bits/char under that scorer —
                    # the record L2 calibrates the margin on. Empty without a
                    # scorer; never a quality.
                    ctx.a_meta["fusion_vetoed"] = _fuse_result.vetoed
                    ctx.a_meta["fusion_scores"] = _fuse_result.scores
                    # Beside it, because `arbitrated` alone cannot say whether the
                    # call was worth making (#406): how many columns disagreed,
                    # and in how many the model chose against the vote. An
                    # arbitration that changed nothing is a majority confirmed at
                    # 3.7-42 s a page, and that is the number #416 needs widened.
                    ctx.a_meta["fusion_disagreed"] = _fuse_result.disagreed
                    ctx.a_meta["fusion_changed"] = _fuse_result.changed
                    ctx.a_meta["fusion_agreement_cer"] = _max_cer
                    ctx.a_meta["fusion_llm_skipped"] = _skip_llm
                    _emit(on_phase, doc_id, "fusion", "A", output=ctx.transcription,
                          decision=f"{_fuse_result.strategy}, "
                                   f"{_fuse_result.disagreed} disagreed, "
                                   f"{_fuse_result.arbitrated} arbitrated, "
                                   f"{_fuse_result.changed} changed, "
                                   f"agreement CER {_max_cer:.1%}"
                                   + (f", vetoed {', '.join(v['label'] for v in _fuse_result.vetoed)}"
                                      if _fuse_result.vetoed else ""))
                    logger.info(
                        f"[Orchestrator] Phase 3: fused ({_fuse_result.strategy}), "
                        f"disagreed={_fuse_result.disagreed} slots, "
                        f"arbitrated={_fuse_result.arbitrated}, "
                        f"changed={_fuse_result.changed}, "
                        f"agreement={_max_cer:.2%}, llm_skipped={_skip_llm}, "
                        f"{len(ctx.transcription)} chars"
                    )
                elif dual_p3.kraken_transcription:
                    # Legacy 2-way reconcile (when fusion is disabled)
                    rec_result = reconcile(ctx.transcription, dual_p3.kraken_transcription)
                    ctx.transcription = rec_result.reconciled
                    _emit(on_phase, doc_id, "reconcile", "A", output=ctx.transcription,
                          decision=f"{rec_result.method}, "
                                   f"agreement={rec_result.agreement_score:.2f}")
                    logger.info(
                        f"[Orchestrator] Phase 3: reconciled ({rec_result.method}), "
                        f"agreement={rec_result.agreement_score:.2f}, "
                        f"{len(ctx.transcription)} chars"
                    )
                # Store kraken metadata in a_meta
                ctx.a_meta["kraken_transcription"] = dual_p3.kraken_transcription
                ctx.a_meta["party_transcription"] = dual_p3.party_transcription
                ctx.a_meta["error_kraken"] = dual_p3.error_kraken
                ctx.a_meta["error_party"] = dual_p3.error_party
                logger.info("[Orchestrator] Phase 3 (kraken re-run) fertig")
            # Record kraken + reconcile stages into RunState
            try:
                from runstate import RunState, DONE, ERROR
                state = RunState.load_or_new(doc_id)
                state.stage_status["model_select"] = DONE
                state.stage_status["kraken"] = DONE
                state.stage_status["reconcile"] = DONE
                state.artifacts["transcription"] = ctx.transcription
                state.artifacts["a_meta"] = ctx.a_meta
                if ctx.recognitions:
                    state.artifacts["recognitions"] = ctx.recognitions
                state.save()
            except Exception as e2:
                logger.warning(f"[Orchestrator] Phase 3 RunState persist skipped: {e2}")
        except Exception as e:
            logger.error(f"[Orchestrator] Phase 3 (kraken re-run) fehlgeschlagen: {e}")
            ctx.errors.append({"agent": "kraken_rerun", "phase": 3, "error": str(e)})
            _emit(on_phase, doc_id, "kraken", "A", status="error", error=str(e))

    # ════════════════════════════════════════════════════════════════════════
    # PHASE 4: Agent C — Entity Extraction
    # ════════════════════════════════════════════════════════════════════════
    if ctx.transcription:
        try:
            ctx.entities = agent_c.extract_entities(doc_id, ctx.transcription)
            logger.info("[Orchestrator] Phase 4 (Agent C) fertig")
            _emit(on_phase, doc_id, "agent_c", "C",
                  output=(ctx.entities or {}).get("entities") or ctx.entities,
                  decision=f"{len((ctx.entities or {}).get('entities', []) or [])} entities")
            try:
                from runstate import RunState, DONE, ERROR
                state = RunState.load_or_new(doc_id)
                state.stage_status["agent_c"] = DONE
                state.artifacts["entities"] = ctx.entities
                state.save()
            except Exception as e2:
                logger.warning(f"[Orchestrator] Phase 4 RunState persist skipped: {e2}")
        except Exception as e:
            logger.error(f"[Orchestrator] Agent C fehlgeschlagen: {e}")
            ctx.errors.append({"agent": "C", "error": str(e)})
            _emit(on_phase, doc_id, "agent_c", "C", status="error", error=str(e))

    # ════════════════════════════════════════════════════════════════════════
    # PHASE 5: Agent D (optional)
    # ════════════════════════════════════════════════════════════════════════
    if run_agent_d:
        try:
            _d_result = agent_d.analyse_corpus(corpus_name="default")
            logger.info("[Orchestrator] Phase 5 (Agent D) fertig")
            _emit(on_phase, doc_id, "agent_d", "D", output=_d_result,
                  decision="corpus analysis done")
            try:
                from runstate import RunState, DONE, ERROR
                state = RunState.load_or_new(doc_id)
                state.stage_status["agent_d"] = DONE
                state.save()
            except Exception as e2:
                logger.warning(f"[Orchestrator] Phase 5 RunState persist skipped: {e2}")
        except Exception as e:
            logger.error(f"[Orchestrator] Agent D fehlgeschlagen: {e}")
            ctx.errors.append({"agent": "D", "error": str(e)})
            _emit(on_phase, doc_id, "agent_d", "D", status="error", error=str(e))

    # ── Persist a RunState so /route can render a populated Gate-1 card ───────
    # The core pipeline does not itself gate; it records the criteria Agent B
    # inferred (script/lang/century/type) so the routing card + uncertainty
    # gating have real values to work with. Human-pinned criteria (from a prior
    # correction) are preserved — we only fill fields not already set.
    try:
        from runstate import RunState, DONE, ERROR
        from agent_a.model_selector import SourceCriteria
        state = RunState.load_or_new(doc_id)
        desc_text = (ctx.description or {}).get("source_description", "")
        src_json = (ctx.description or {}).get("source_json")
        if desc_text or src_json:
            crit = SourceCriteria.from_agent_b_and_json(desc_text, src_json)
            for k, v in {
                "script": crit.script,
                "lang": crit.lang or lang,
                "century": crit.century,
                "document_type": crit.document_type,
                "region": crit.region,
            }.items():
                if v is not None and k not in state.criteria:
                    state.criteria[k] = v
        state.artifacts["transcription"] = ctx.transcription
        state.save()
    except Exception as e:
        logger.warning(f"[Orchestrator] RunState persist skipped ({doc_id}): {e}")

    # ── Persist RunState (single source of truth) ─────────────────────────
    # RunState is kept up-to-date after every phase so a crash at any point
    # leaves a resumable, partially-done record in data/runs/<doc_id>.json.
    # pipeline.json is derived from it on completion — never written directly.
    try:
        from runstate import RunState, DONE, ERROR
        state = RunState.load_or_new(doc_id)
        # Carry source_url forward
        state.source_url = ctx.source_url
        if ctx.collection:
            state.collection = ctx.collection
        # Persist a back-compat hint so downstream readers know which version
        # of the pipeline produced this RunState.
        state.artifacts["pipeline_version"] = "225-derived"
        state.save()
    except Exception as e:
        logger.warning(f"[Orchestrator] RunState persist skipped ({doc_id}): {e}")

    # Derive pipeline.json from RunState (same shape as old ctx.to_json())
    _save_pipeline_result(doc_id, ctx, from_runstate=True)
    # `publish=False` is how the batch runner takes this over: it commits N
    # documents in one commit (#394), and the output repo rebuilds its index
    # once per commit. Publishing here as well would be the 500-commits-per-
    # holding this replaced.
    if publish:
        _published, _detail = _publish_outputs(doc_id, ctx.source_url)
        _emit(on_phase, doc_id, "publish", "publish_github",
              output=ctx.source_url or doc_id, decision=_detail)
    else:
        _emit(on_phase, doc_id, "publish", "publish_github",
              output=doc_id, decision="deferred to the batch publish (#394)")

    return ctx.to_json()


def _publish_outputs(doc_id: str, source_url: Optional[str] = None) -> tuple[bool, str]:
    """Publish this doc's outputs to the GitHub output repo (#200), linking back
    to ``source_url`` (#208).

    Opt-in (ENABLE_GITHUB_PUBLISH) and non-fatal — any failure is swallowed so
    publishing never breaks the pipeline.

    Returns ``(published, detail)`` so the caller can emit a truthful publish event
    (#288): publishing is off by default, and a bare "done" when nothing was
    published would be exactly the false-green signal V-2 exists to remove.
    Callers that don't care (ingest.py) simply ignore it.
    """
    try:
        from utils import publish_github
        if not publish_github.is_enabled():
            return False, "disabled (ENABLE_GITHUB_PUBLISH=false)"
        # publish_doc's return value, not the fact that it returned. It yields
        # None whenever it did not publish — no artifacts, or an API call it
        # swallowed into a warning — and reporting "published" regardless was
        # the false-green signal this function's own docstring says it exists
        # to remove.
        url = publish_github.publish_doc(doc_id, source_url=source_url)
        if url:
            return True, "published to the outputs repo"
        return False, ("publish_doc published nothing: no artifacts to "
                       "publish, or the API call failed — see the log")
    except Exception as e:
        logger.warning(f"[Orchestrator] GitHub publish skipped ({doc_id}): {e}")
        return False, str(e)


_GATEWAY_REGISTRY_CACHE = None


def _gateway_registry() -> list:
    """The ATR gateway's model registry, fetched once per process (#277).

    Used to map local model ids (kraken Zenodo DOI / TrOCR HF repo) to the ids the
    gateway actually accepts. Unavailable gateway → [] → callers fall back to raw
    ids (kraken DOIs still resolve; TrOCR would 404, which surfaces as an engine
    error rather than a silent wrong-model call).
    """
    global _GATEWAY_REGISTRY_CACHE
    if _GATEWAY_REGISTRY_CACHE is None:
        try:
            from agent_a.kraken_client import KrakenHTTPClient
            with KrakenHTTPClient() as c:
                _GATEWAY_REGISTRY_CACHE = c.list_models()
        except Exception as e:
            logger.warning(f"[ensemble] gateway registry unavailable, using raw ids: {e}")
            _GATEWAY_REGISTRY_CACHE = []
    return _GATEWAY_REGISTRY_CACHE


def _veto_scorer_for(ctx, page):
    """The scorer fusion may veto with on this page (#491 L3), or None.

    The cell comes from Agent B's description as the model selector reads it
    (lang, region, document_type, century), with the historian's pins from the
    run state on top: a pinned century is the historian's, not the model's.
    Off by default (``FUSION_SCORER_VETO``); never fatal — no scorer, no veto,
    the page fuses as before.
    """
    try:
        if not getattr(config, "FUSION_SCORER_VETO", False):
            return None
        from agent_a.model_selector import SourceCriteria
        from scorer_reader import veto_scorer
        desc = ctx.description or {}
        crit = SourceCriteria.from_agent_b_and_json(desc.get("source_description", ""),
                                                    desc.get("source_json"))
        criteria = {k: getattr(crit, k, None) for k in ("lang", "region", "document_type", "century")}
        try:
            from runstate import RunState
            state = RunState.load(ctx.doc_id)
            for k in criteria:
                if state is not None and state.criteria.get(k) is not None:
                    criteria[k] = state.criteria[k]
        except Exception:
            pass
        return veto_scorer(criteria, page=page)
    except Exception as exc:
        logger.warning(f"[Orchestrator] no scorer veto for {getattr(ctx, 'doc_id', '?')}: {exc}")
        return None


def _recognize_page_ensemble(img, criteria):
    """#272: run the multi-engine ensemble on one page — VLM + best kraken + best
    TrOCR (≥ ENSEMBLE_MIN_ENGINES), expanding with the next-ranked model while the
    candidates disagree, then fuse. Real backends: VLM via GPUStack, kraken/TrOCR
    via the ATR gateway ``/ocr`` with the explicit model id (#25), resolved to the
    gateway's registry id (#277). Returns the ensemble.EnsembleResult."""
    from agent_a import ensemble
    from agent_a.model_selector import RecognitionResult
    from agent_a.dual_pipeline import _run_vlm
    from agent_a.kraken_client import KrakenHTTPClient, KrakenClientError

    registry = _gateway_registry()

    def _recognize_fn(pick, image_path):
        p = Path(image_path)
        if pick.engine == "vlm":
            # The record names what ran, not what was planned (#537). It used to
            # carry pick.model_id, which comes from the registry, while the call
            # went to config.GPUSTACK_MODEL_VISION — so every VLM reading was
            # attributed to internvl3-8b while qwen3.8-27b produced it.
            #
            # The pick's id is deliberately NOT sent as the request here. There
            # is exactly one VLM pick and its id is the registry's, which still
            # disagrees with config (#538); honouring it would swap a 27.7 % CER
            # model for a 189.8 % one. Wiring pick → request belongs with the
            # VLM selection it would serve (#539).
            text, score, model_id = _run_vlm(p)
            return RecognitionResult(engine="vlm", model_id=model_id,
                                     text=text, confidence=score)
        # local id (kraken DOI / TrOCR HF repo) → the gateway's registry id (#277)
        gw_id = ensemble.resolve_gateway_id(pick, registry)
        try:
            # read() picks /ocr or /recognize from the engine. transcribe() was
            # hardcoded here, which meant only kraken and TrOCR could ever be
            # addressed: the gateway answers a vllm or party id on /ocr with a
            # 400 naming the other endpoint (#540). Note the engine name — the
            # gateway's VLM engine is "vllm", which falls past the "vlm" branch
            # above and would have landed here.
            with KrakenHTTPClient() as c:
                res = c.read(p, model=gw_id, engine=pick.engine)
            # #595: timing_ms and segmented_by were measured by the gateway,
            # landed in KrakenResult, and were dropped here — which is why every
            # recognition in pipeline.json read `timing_ms: 0`, including an
            # 824-character VLM call. Zero milliseconds is not a measurement.
            return RecognitionResult(engine=pick.engine, model_id=gw_id,
                                     text=res.text, confidence=res.confidence,
                                     timing_ms=res.timing_ms,
                                     segmented_by=res.segmented_by)
        except KrakenClientError as e:
            return RecognitionResult(engine=pick.engine, model_id=gw_id,
                                     text="", error=str(e))

    result = ensemble.recognize_ensemble(
        img, criteria, _recognize_fn,
        min_engines=config.ENSEMBLE_MIN_ENGINES,
        max_loops=config.ENSEMBLE_MAX_LOOPS,
        agreement_cer=config.ENSEMBLE_AGREEMENT_CER,
        per_engine=getattr(config, "ENSEMBLE_PER_ENGINE", 3),
        escalation_batch=getattr(config, "ENSEMBLE_ESCALATION_BATCH", 2),
    )
    # Tag every candidate with its source page (#284) so a multi-page order's
    # exports can be attributed to the page they transcribe.
    page = Path(img).name
    for rec in result.recognitions:
        try:
            rec.page = page
        except Exception:                       # plain-dict candidates (tests)
            if isinstance(rec, dict):
                rec["page"] = page
    return result


class _NoCriteria(Exception):
    """Agent B gave us nothing to match on — skip the Phase-3 re-run (#299)."""


def _emit_model_select(on_phase, doc_id: str, criteria, *, label: str) -> None:
    """Emit the model plan for one ensemble pass (#288/#299).

    plan_models is pure selection (no I/O), so calling it here purely to report the
    plan is cheap — and it is the number that matters: with empty criteria the
    picks score ~0.05/0.20 ("no match"), with Agent B's criteria the right model
    should top the list. That contrast is the whole point of #299, so make it
    visible rather than inferable from a later log line.
    """
    try:
        from agent_a import ensemble
        picks = ensemble.plan_models(
            criteria, per_engine=getattr(config, "ENSEMBLE_PER_ENGINE", 3))
        # score_label, not f"{score:.2f}": an unscored pick must not reach a
        # person as a number, least of all as 1.00 next to measured ones (#649).
        top = "; ".join(f"{p.engine}/{p.model_id} {p.score_label()}" for p in picks[:3])
        _emit(on_phase, doc_id, "model_select", "A",
              output=[f"{p.engine}/{p.model_id} score={p.score_label()}"
                      for p in picks[:5]],
              decision=f"{label}: {top}")
    except Exception as e:
        logger.warning(f"[Orchestrator] model_select emit skipped: {e}")


def _record_no_merge_vote(doc_id: str, page: str, er, criteria=None,
                          on_phase=None) -> None:
    """Record a no-merge page's candidates as Gate-2 vote paths (#313).

    #300 selects the best single candidate at high disagreement rather than blend —
    but "best" there is the model-MATCH score, a prior on fit-to-source, not a
    measurement of output quality. On BAT_664 the 0.20-scored escriptmask read
    better than the 0.80-scored kurrent model (#298), so at this disagreement level
    the right reading is genuinely a human call. This makes the decision VOTEABLE
    without blocking: the auto-pick stays the working transcription, and the
    candidates are written as Gate-2 ``paths`` so the existing voting card
    (#290/#293) can render and a vote can override via
    ``voting.apply_winner`` → ``path_compare.apply_path_choice``.

    This records; it does not POST. Posting the card to Discord from the headless
    pipeline is pipeline→Discord plumbing that belongs with the #286/#289 progress
    work — the seam #300 explicitly left open. Persistence (#150) already rebuilds a
    Gate-2 view from ``paths`` once a message id exists, so posting is all that
    remains.
    """
    if not (getattr(er, "no_merge", False) and getattr(er, "recognitions", None)):
        return
    try:
        from runstate import RunState

        def _text(r):
            return (r.get("text", "") if isinstance(r, dict)
                    else getattr(r, "text", "")) or ""

        def _err(r):
            return (r.get("error", "") if isinstance(r, dict)
                    else getattr(r, "error", "")) or ""

        def _label(r):
            eng = (r.get("engine") if isinstance(r, dict) else getattr(r, "engine", "")) or "?"
            mid = (r.get("model_id") if isinstance(r, dict) else getattr(r, "model_id", "")) or ""
            base = f"{eng}/{mid}" if mid else eng
            return f"{page}:{base}" if page else base

        # every non-empty, error-free candidate becomes a voteable path
        paths = {_label(r): _text(r) for r in er.recognitions
                 if _text(r).strip() and not _err(r)}
        if len(paths) < 2:
            return
        state = RunState.load_or_new(doc_id)
        existing = state.artifacts.get("paths") or {}
        existing.update(paths)
        state.artifacts["paths"] = existing
        # the score-ranked auto-pick, recorded as the default (a vote overrides it)
        state.gate_decisions.setdefault("gate2_auto", {})[page or "_"] = _label(er.selected)
        state.gate_decisions["gate2_vote_warranted"] = True
        # Context the preference log needs (#332): the ranks the SELECTOR actually
        # used (via ensemble.rank_candidates — not a re-derivation, which could
        # drift and make the metric lie), the measured disagreement, and the
        # criteria bucket these candidates were planned from. Recorded here because
        # this is the only moment all three are known together.
        try:
            from agent_a.ensemble import rank_candidates
            ranked = rank_candidates(er.recognitions, getattr(er, "ran", []) or [],
                                    criteria)
            ranks = {_label(rec): i + 1 for i, (rec, _pick) in enumerate(ranked)}
            # The recognitions carry the GATEWAY id (resolve_gateway_id, #277) while
            # the model selector and the routing prior work in LOCAL ids (kraken =
            # Zenodo DOI, TrOCR = HF repo). For kraken the two share no substring —
            # "10.5281/zenodo.15030337" vs "kraken-early_modern_german" — so without
            # recording the pairing here the preference-derived prior could never
            # match a registry model and would be silently inert (#335).
            local_ids = {_label(rec): getattr(pick, "model_id", "")
                         for rec, pick in ranked}
        except Exception:                              # ranking is best-effort context
            ranks, local_ids = {}, {}
        crit = {
            "script": getattr(criteria, "script", None),
            "century": getattr(criteria, "century", None),
            "lang": getattr(criteria, "lang", None),
        }
        ctx_all = state.gate_decisions.setdefault("gate2_context", {})
        prev = (ctx_all.get(page or "_") or {}).get("criteria") or {}
        # Pass 1 runs BLIND (SourceCriteria() — every field None); pass 2 runs with
        # Agent B's real criteria. Last-write-wins would let the blind placeholder
        # stand whenever pass 2 is skipped, filing the preference under
        # (None, None, None). Absence of knowledge must not overwrite knowledge.
        if not any(crit.values()) and any(prev.values()):
            crit = prev
        ctx_all[page or "_"] = {
            "ranks": ranks,
            "local_ids": local_ids,
            "max_pairwise_cer": getattr(er, "max_pairwise_cer", None),
            "criteria": crit,
        }
        state.save()
        logger.info(f"[Orchestrator] {page}: recorded {len(paths)} no-merge "
                    f"candidate(s) as Gate-2 vote paths (#313)")
        # Tell the historian a vote is waiting (#313). Until now a no-merge produced
        # a logger.info and nothing else: gate2_vote_warranted was written and read
        # by no one, and the card was reachable only by someone who already knew to
        # run /votes. #313's acceptance is that the historian is SHOWN the readings,
        # and an unannounced card does not meet it — the preference log (#332) held
        # a single event for days because nothing ever surfaced one.
        _emit(on_phase, doc_id, "gate2_vote", "A", status="waiting",
              decision=(f"{len(paths)} Lesarten uneinig "
                        f"(max. paarweise CER {getattr(er, 'max_pairwise_cer', 0.0):.0%}) "
                        f"— /votes {doc_id}"))
    except Exception as e:
        logger.warning(f"[Orchestrator] no-merge vote record skipped ({page}): {e}")


def _ensemble_pass(pages, criteria, ctx, doc_id: str, on_phase, *, label: str,
                   page_headers: bool = True, criteria_for=None):
    """Run the page ensemble over every page with one set of criteria (#299).

    Shared by Phase 1 (blind criteria) and Phase 3 (Agent B's criteria) so the two
    passes cannot drift apart, and by the grouped and single-doc pipelines so those
    cannot either (#320). New candidates are appended to ``ctx.recognitions`` — the
    first pass is never discarded, it is evidence, and #284 exports every candidate
    for comparison.

    ``page_headers`` writes a ``--- <page> ---`` separator before each page. A
    multi-page order needs it to stay attributable; a single-doc run has exactly one
    page, where it would be new noise in an output format that never had it.

    ``criteria_for(img)`` may override the criteria for a single page. An order is
    not uniform: saa-0428 has German front matter and Latin charters, and one set of
    criteria for the whole cartulary read the Latin with a German model (#375).
    """
    parts, scores = [], []
    for img in pages:
        try:
            page_criteria = criteria
            if criteria_for is not None:
                try:
                    page_criteria = criteria_for(img) or criteria
                except Exception as e:            # never let this break the page
                    logger.warning(f"[Orchestrator] page criteria failed ({img.name}): {e}")
            er = _recognize_page_ensemble(img, page_criteria)
            parts.append(f"--- {img.name} ---\n{er.text}" if page_headers else er.text)
            # Agreement-based QA, clamped to [0, 1]. CER is unbounded above: it is
            # edits/reference-length, so when candidates disagree in LENGTH as well
            # as content it exceeds 100% — a real run measured 194.8% CER, giving a
            # QA of -0.95, which was then averaged into the order's score and
            # written into the .txt header. "Negative quality" is not a reading
            # anyone can act on; total disagreement is simply 0.
            # Only a page with something to compare gets a quality score. With a
            # single usable candidate max_pairwise_cer is 0.0 for want of a pair,
            # and 1.0 - 0.0 = 1.0 reported PERFECT agreement on a page where two of
            # three engines had failed (#367). That is the inverse of #300: it
            # manufactures certainty from absence, and does so exactly when the
            # system is broken and the number is least likely to be questioned.
            if getattr(er, "usable", 0) >= 2:
                scores.append(round(max(0.0, min(1.0, 1.0 - er.max_pairwise_cer)), 2))
            for rec in er.recognitions:
                if rec not in ctx.recognitions:
                    ctx.recognitions.append(rec)
            _usable = getattr(er, "usable", 0)
            _agree = (f"agreement CER {er.max_pairwise_cer:.2%}" if _usable >= 2
                      else "agreement not measurable (<2 usable candidates)")
            _tm = getattr(er, "timings", None) or {}
            _tstr = ""
            if _tm:
                _calls = " ".join(f"{c['engine']}:{c['s']:.0f}s" for c in _tm.get("calls", []))
                _tstr = (f" | {_tm.get('total', 0):.0f}s = plan {_tm.get('plan', 0):.0f}"
                         f" + init {_tm.get('initial', 0):.0f}"
                         f" + esc {_tm.get('escalation', 0):.0f}"
                         f" + fuse {_tm.get('fuse', 0):.0f}"
                         f" + other {_tm.get('other', 0):.0f}"
                         f" [cer {_tm.get('cer', 0):.0f}, calls Σ{_tm.get('calls_sum', 0):.0f}: {_calls}]")
            logger.info(f"[Orchestrator] {img.name}: {label} ensemble "
                        f"{_usable} usable of {len(er.recognitions)} attempted, "
                        f"{er.loops} loop(s), {_agree}{_tstr}")
            _record_no_merge_vote(doc_id, img.name, er, page_criteria, on_phase=on_phase)
            # One event per candidate, so the historian sees WHICH engine read what —
            # the u-17__ failure was invisible precisely because only the merged text
            # was ever shown.
            for rec in er.recognitions:
                _emit(on_phase, doc_id, "vlm", "A",
                      status="error" if rec.error else "done",
                      output=rec.text, error=rec.error or "",
                      decision=f"{img.name} · {label} · {rec.engine}/{rec.model_id}")
            _emit(on_phase, doc_id, "vlm", "A", output=er.text,
                  status="done" if _usable >= 2 else "error",
                  error=("" if _usable >= 2 else
                         f"only {_usable} of {len(er.recognitions)} engine(s) "
                         f"produced text — no agreement measurable"),
                  decision=f"{img.name} · {label} ensemble: {_usable} usable of "
                           f"{len(er.recognitions)} attempted, {er.loops} loop(s), "
                           + (f"agreement CER {er.max_pairwise_cer:.1%}"
                              if _usable >= 2 else "agreement n/a"))
        except Exception as e:
            logger.error(f"[Orchestrator] Agent A Seite {img.name} fehlgeschlagen: {e}")
            ctx.errors.append({"agent": "A", "page": img.name, "error": str(e)})
            _emit(on_phase, doc_id, "vlm", "A", status="error", error=str(e),
                  decision=img.name)
    return parts, scores


def _apply_gate1_pins(criteria, doc_id: str, ctx, on_phase=None):
    """Let fields a historian confirmed at Gate 1 override the fresh description.

    ``RunState.invalidate`` already pins a corrected field into ``state.criteria``
    (CRITERIA_FIELDS), but nothing read it back: pass 2 rebuilt SourceCriteria from
    whatever Agent B said this time, so a correction survived in the record and was
    ignored in the routing. With #379's variance that is not a rare collision — the
    describer changes its mind between runs on its own.

    The superseded value is recorded on the description rather than dropped: it says
    something about the describer's reliability, which #380 wants to measure.
    """
    try:
        from dataclasses import replace
        from runstate import CRITERIA_FIELDS, RunState

        pinned = {k: v for k, v in (RunState.load_or_new(doc_id).criteria or {}).items()
                  if k in CRITERIA_FIELDS and v is not None}
        if not pinned:
            return criteria

        superseded = {}
        for field, value in pinned.items():
            fresh = getattr(criteria, field, None)
            if fresh is not None and fresh != value:
                superseded[field] = fresh
            criteria = replace(criteria, **{field: value})
        # keep the language SET consistent with a pinned primary language
        if "lang" in pinned:
            rest = [l for l in (getattr(criteria, "langs", None) or []) if l != pinned["lang"]]
            criteria = replace(criteria, langs=[pinned["lang"]] + rest)

        if superseded:
            # NOT `(ctx.description or {})[...]` — an empty dict is falsy, so that
            # idiom writes into a fresh throwaway and silently loses the provenance
            # in exactly the common case.
            try:
                if isinstance(getattr(ctx, "description", None), dict):
                    ctx.description["superseded_by_gate1"] = superseded
            except Exception:                       # description may be immutable
                pass
            logger.info(f"[Orchestrator] Gate-1 pins override Agent B: {superseded}")
            _emit(on_phase, doc_id, "model_select", "A",
                  decision="Gate-1 gepinnt: " + ", ".join(
                      f"{k}={pinned[k]} (statt {v})" for k, v in superseded.items()))
        return criteria
    except Exception as e:                          # pins are a refinement, never fatal
        logger.warning(f"[Orchestrator] Gate-1 pin application failed: {e}")
        return criteria


def _page_criteria_fn(criteria_b, ctx, doc_id: str, on_phase):
    """Per-page criteria for pass 2, differing only in ``lang``.

    Script and dating are properties of the codex and hold across an order; the
    LANGUAGE does not. saa-0428 is a cartulary with German front matter and Latin
    charters, and one language for the whole order read the Latin charters with a
    German Kurrent model while a Middle Latin model sat unused (#375).

    **A page is not a language either.** The register can switch between sentences —
    a German entry quoting a Latin formula, a Latin charter naming German persons —
    and Agent B said exactly that about this manuscript. The page is simply the unit
    the pipeline already has; it is a better approximation than the order, not a
    correct one. Sub-page language would need line- or region-level criteria, which
    the ensemble has no shape for today.

    Returns ``None`` when there is nothing to specialise: fewer than two declared
    languages, no pass-1 text for the page, or a page the detector cannot call. The
    order-level criteria then apply unchanged, which is the pre-#375 behaviour.
    """
    langs = list(getattr(criteria_b, "langs", None) or [])
    if len(langs) < 2:
        return None

    from agent_a.model_selector import detect_language
    from dataclasses import replace

    def _page_text(name: str) -> str:
        out = []
        for rec in (getattr(ctx, "recognitions", None) or []):
            page = rec.get("page") if isinstance(rec, dict) else getattr(rec, "page", "")
            if page != name:
                continue
            text = rec.get("text") if isinstance(rec, dict) else getattr(rec, "text", "")
            err = rec.get("error") if isinstance(rec, dict) else getattr(rec, "error", "")
            if text and not err:
                out.append(text)
        return "\n".join(out)

    def _for(img):
        name = Path(img).name
        found = detect_language(_page_text(name), langs)
        if not found or found == getattr(criteria_b, "lang", None):
            return None                      # nothing to change
        _emit(on_phase, doc_id, "model_select", "A",
              decision=f"{name} · Seitensprache {found} (Auftrag: "
                       f"{'/'.join(langs)})")
        logger.info(f"[Orchestrator] {name}: page language {found} "
                    f"(order declares {'/'.join(langs)})")
        return replace(criteria_b, lang=found, langs=[found] + [l for l in langs
                                                               if l != found])
    return _for


def _criteria_rerun(pages, ctx, doc_id: str, on_phase, *, avg_qa: float,
                    source_tag: str, page_headers: bool = True):
    """Phase 3 (#299): re-read the pages with the models Agent B's description implies.

    Phase 1 runs blind — no description exists yet — so its criteria are empty and
    every model scores "no match" (measured on tei: kraken 0.05, TrOCR 0.20). Agent
    B then identifies the source correctly, and without this the knowledge is thrown
    away: the right model is only ever reached by accident, when the disagreement
    loop happens to add it.

    Shared by both pipelines (#320). Returns ``(transcription, avg_qa)`` — unchanged
    from the arguments when the re-run does not apply, so the caller can assign
    unconditionally.
    """
    if not (ctx.transcription and ctx.description):
        return ctx.transcription, avg_qa
    try:
        from agent_a.model_selector import SourceCriteria
        criteria_b = SourceCriteria.from_agent_b_and_json(
            ctx.description.get("source_description", ""),
            ctx.description.get("source_json"),
        )
        # A Gate-1 correction is a historian's statement about the source; a later
        # re-description is a guess. The guess must not overwrite it (#388). Agent
        # B's fresh value is kept on the description for provenance — it is
        # evidence about the describer, not about the manuscript — but never routes.
        criteria_b = _apply_gate1_pins(criteria_b, doc_id, ctx, on_phase)
        # Gate on the CRITERIA, not on low_confidence. #301 describes from the IMAGE
        # when the transcription is unreadable — honestly flagged low_confidence but
        # carrying real script/century, which is precisely the case this re-run
        # exists to rescue. Gating on the flag would make #301 inert.
        if not (criteria_b.script or criteria_b.century or criteria_b.lang):
            logger.info("[Orchestrator] Phase 3 (#299) skipped — Agent B "
                        "produced no criteria to match on")
            return ctx.transcription, avg_qa
        _emit_model_select(on_phase, doc_id, criteria_b, label="from Agent B")
        parts_b, scores_b = _ensemble_pass(pages, criteria_b, ctx, doc_id, on_phase,
                                           label="pass 2 (criteria)",
                                           page_headers=page_headers,
                                           criteria_for=_page_criteria_fn(
                                               criteria_b, ctx, doc_id, on_phase))
        if not parts_b:
            return ctx.transcription, avg_qa
        text = "\n\n".join(parts_b).strip()
        new_qa = round(sum(scores_b) / len(scores_b), 2) if scores_b else avg_qa
        ctx.a_meta["qa_score"] = new_qa
        ctx.a_meta["source"] = source_tag
        ctx.a_meta["criteria_rerun"] = True
        agent_a.save_transcription(doc_id, text, new_qa, "grouped")
        logger.info(f"[Orchestrator] Phase 3 (#299): criteria re-run done — "
                    f"QA {new_qa:.2f}, {len(text)} chars")
        try:
            from runstate import RunState, DONE
            state = RunState.load_or_new(doc_id)
            state.stage_status["model_select"] = DONE
            state.stage_status["kraken"] = DONE
            state.artifacts["transcription"] = text
            state.artifacts["a_meta"] = ctx.a_meta
            if ctx.recognitions:          # BOTH passes — the first is evidence
                state.artifacts["recognitions"] = ctx.recognitions
            state.save()
        except Exception as e2:
            logger.warning(f"[Orchestrator] Phase 3 RunState persist skipped: {e2}")
        return text, new_qa
    except Exception as e:
        logger.error(f"[Orchestrator] Phase 3 (#299) criteria re-run failed: {e}")
        ctx.errors.append({"agent": "kraken_rerun", "phase": 3, "error": str(e)})
        _emit(on_phase, doc_id, "kraken", "A", status="error", error=str(e))
        return ctx.transcription, avg_qa


def run_full_pipeline_group(
    doc_id: str,
    image_paths: list,
    run_agent_d: bool = False,
    on_phase=None,
    publish: bool = True,
    collection: str = "",
) -> PipelineResult:
    """Process a set of images as ONE multi-page document (a WebDAV "order"/folder).

    ``collection`` is the holding the order belongs to (#383) — see
    :func:`run_full_pipeline`.

    Agent A transcribes each page; the pages are combined into a single
    transcription (one .txt named after the order), then Agent B (one source
    description) and Agent C (entities over the whole order) run on it.
    """
    # Natural sort: page_2, page_10 (not page_10, page_2)
    def _natural_key(name: str):
        return [int(c) if c.isdigit() else c.lower() for c in re.split(r"(\d+)", name)]
    pages = sorted((Path(p) for p in image_paths), key=lambda p: _natural_key(p.name))
    ctx = PipelineContext(doc_id)
    ctx.collection = collection or ""
    # Link the order back to its source folder (first page's parent), if a base is set.
    if pages and getattr(config, "SOURCE_URL_BASE", ""):
        ctx.source_url = f"{config.SOURCE_URL_BASE}/{pages[0].parent.name}"
    logger.info(f"[Orchestrator] Order-Pipeline: {doc_id} ({len(pages)} Seite(n))")

    # PHASE 1: per-page recognition → combined transcription.
    # #272: when ENABLE_ENSEMBLE_HTR is on, each page runs the multi-engine
    # ensemble (VLM + kraken + TrOCR + disagreement-driven feedback loop) instead
    # of VLM-only — the u-17__ failure was a VLM repetition-collapse with no other
    # engine to outvote it. OFF → the original VLM-only behaviour (byte-identical).
    use_ensemble = getattr(config, "ENABLE_ENSEMBLE_HTR", False) and DUAL_AVAILABLE
    criteria = None
    if use_ensemble:
        try:
            from agent_a.model_selector import SourceCriteria
            criteria = SourceCriteria()   # general pool (no source description yet in Phase 1)
        except Exception as e:
            logger.warning(f"[Orchestrator] ensemble disabled (criteria init failed): {e}")
            use_ensemble = False

    if use_ensemble:
        _emit_model_select(on_phase, doc_id, criteria, label="blind (no description yet)")
        parts, scores = _ensemble_pass(pages, criteria, ctx, doc_id, on_phase,
                                       label="pass 1")
    else:
        parts, scores = [], []
        for img in pages:
            try:
                r = agent_a.transcribe_image(img)
                parts.append(f"--- {img.name} ---\n{r.get('transcription', '')}")
                scores.append(r.get("qa_score", 0.0))
                _emit(on_phase, doc_id, "vlm", "A", output=r.get("transcription", ""),
                      decision=f"{img.name} · qa={r.get('qa_score', 0.0)}")
            except Exception as e:
                logger.error(f"[Orchestrator] Agent A Seite {img.name} fehlgeschlagen: {e}")
                ctx.errors.append({"agent": "A", "page": img.name, "error": str(e)})
                _emit(on_phase, doc_id, "vlm", "A", status="error", error=str(e),
                      decision=img.name)
    ctx.transcription = "\n\n".join(parts).strip()
    avg_qa = round(sum(scores) / len(scores), 2) if scores else 0.0
    ctx.a_meta = {"pages": len(pages), "qa_score": avg_qa,
                  "source": "grouped-ensemble" if use_ensemble else "grouped"}
    if ctx.transcription:
        agent_a.save_transcription(doc_id, ctx.transcription, avg_qa, "grouped")
        try:
            from runstate import RunState, DONE, ERROR
            state = RunState.load_or_new(doc_id)
            state.stage_status["vlm"] = DONE
            state.artifacts["transcription"] = ctx.transcription
            state.artifacts["a_meta"] = ctx.a_meta
            if ctx.recognitions:                       # #272 ensemble candidates
                state.artifacts["recognitions"] = ctx.recognitions
            if ctx.collection:
                state.collection = ctx.collection
            state.save()
        except Exception as e2:
            logger.warning(f"[Orchestrator] Group Phase 1 RunState persist skipped: {e2}")

    # PHASE 2: Agent B — one source description for the whole order, from k pages
    # at even intervals rather than page 1 alone (#771): page 1 of a copy book is
    # often the cover, the index or a later addition.
    if ctx.transcription:
        try:
            import page_sample
            from page_features import image_features
            # Which pages (#774): the spread (#771), or the most and the least
            # typical among them when AGENT_B_PAGE_CHOICE=typical.
            chosen = page_sample.choose(
                len(pages), config.AGENT_B_PAGES, config.AGENT_B_PAGE_CHOICE,
                features=lambda i: image_features(pages[i]))
            shown = [str(pages[i]) for i, _ in chosen]
            roles = {Path(pages[i]).name: role for i, role in chosen
                     if role != page_sample.SAMPLE}
            ctx.description = _describe_cached(
                doc_id, ctx.transcription, pages,
                (shown if len(shown) > 1 else (shown[0] if shown else None)), on_phase,
                page_roles=roles or None)
            _hand_hint(doc_id, pages, ctx.description, on_phase)          # #777
            try:
                from runstate import RunState, DONE, ERROR
                state = RunState.load_or_new(doc_id)
                state.stage_status["agent_b"] = DONE
                state.artifacts["description"] = ctx.description
                # The order's pages, so a later script pin can file the order as
                # an exemplar (#776) — the description keeps only file names.
                state.artifacts["page_images"] = [str(p) for p in pages]
                state.save()
            except Exception as e2:
                logger.warning(f"[Orchestrator] Group Phase 2 RunState persist skipped: {e2}")
            _emit(on_phase, doc_id, "agent_b", "B",
                  output=(ctx.description or {}).get("source_json"),
                  decision=(ctx.description or {}).get("source_description", "")[:80])
        except Exception as e:
            logger.error(f"[Orchestrator] Agent B fehlgeschlagen: {e}")
            ctx.errors.append({"agent": "B", "error": str(e)})
            _emit(on_phase, doc_id, "agent_b", "B", status="error", error=str(e))

    # ════════════════════════════════════════════════════════════════════════
    # PHASE 3 (#299): re-run recognition with Agent B's criteria.
    #
    # Phase 1 has no description yet, so it plans with EMPTY criteria and picks
    # blind — measured on tei: kraken 0.05, TrOCR 0.20, "no match". Agent B then
    # identifies the source correctly, and until now that knowledge was thrown
    # away: the grouped path had no Phase 3, unlike run_full_pipeline. The right
    # model was only ever reached by accident, when the disagreement loop happened
    # to add it. This closes the loop — describe the source, then read it again
    # with the model that description implies.
    # ════════════════════════════════════════════════════════════════════════
    if use_ensemble:
        ctx.transcription, avg_qa = _criteria_rerun(
            pages, ctx, doc_id, on_phase, avg_qa=avg_qa,
            source_tag="grouped-ensemble-criteria")

    # PHASE 4: Agent C — entities across the order
    if ctx.transcription:
        try:
            ctx.entities = agent_c.extract_entities(doc_id, ctx.transcription)
            try:
                from runstate import RunState, DONE, ERROR
                state = RunState.load_or_new(doc_id)
                state.stage_status["agent_c"] = DONE
                state.artifacts["entities"] = ctx.entities
                state.save()
            except Exception as e2:
                logger.warning(f"[Orchestrator] Group Phase 3 RunState persist skipped: {e2}")
            _emit(on_phase, doc_id, "agent_c", "C",
                  output=(ctx.entities or {}).get("entities") or ctx.entities,
                  decision=f"{len((ctx.entities or {}).get('entities', []) or [])} entities")
        except Exception as e:
            logger.error(f"[Orchestrator] Agent C fehlgeschlagen: {e}")
            ctx.errors.append({"agent": "C", "error": str(e)})
            _emit(on_phase, doc_id, "agent_c", "C", status="error", error=str(e))

    # PHASE 5: optional corpus analysis over just this order
    if run_agent_d:
        try:
            _d_result = agent_d.analyse_corpus(corpus_name=doc_id, doc_ids=[doc_id])
            _emit(on_phase, doc_id, "agent_d", "D", output=_d_result,
                  decision="corpus analysis done")
        except Exception as e:
            ctx.errors.append({"agent": "D", "error": str(e)})
            _emit(on_phase, doc_id, "agent_d", "D", status="error", error=str(e))

    _save_pipeline_result(doc_id, ctx)
    # `publish=False` is how the batch runner takes this over: it commits N
    # documents in one commit (#394), and the output repo rebuilds its index
    # once per commit. Publishing here as well would be the 500-commits-per-
    # holding this replaced.
    if publish:
        _published, _detail = _publish_outputs(doc_id, ctx.source_url)
        _emit(on_phase, doc_id, "publish", "publish_github",
              output=ctx.source_url or doc_id, decision=_detail)
    else:
        _emit(on_phase, doc_id, "publish", "publish_github",
              output=doc_id, decision="deferred to the batch publish (#394)")
    logger.info(f"[Orchestrator] Order fertig: {doc_id} (QA {avg_qa:.2f}, {len(pages)} Seiten)")
    return ctx.to_json()


def run_agent_a(file_path: str | Path) -> dict:
    """Nur Agent A (HTR)."""
    return agent_a.process_file(file_path)


def run_agent_b(doc_id: str) -> dict:
    """Agent B mit bestehender Transkription."""
    txt_path = config.TRANSCRIPTIONS_DIR / f"{doc_id}.txt"
    if not txt_path.exists():
        raise FileNotFoundError(f"Transkription nicht gefunden: {doc_id}")
    transcription = txt_path.read_text(encoding="utf-8")
    # Strip header
    if transcription.startswith("#"):
        transcription = transcription.split("\n\n", 1)[-1]
    return agent_b.describe(doc_id, transcription)


def run_agent_c(doc_id: str) -> dict:
    """Agent C mit bestehender Transkription."""
    txt_path = config.TRANSCRIPTIONS_DIR / f"{doc_id}.txt"
    if not txt_path.exists():
        raise FileNotFoundError(f"Transkription nicht gefunden: {doc_id}")
    transcription = txt_path.read_text(encoding="utf-8")
    if transcription.startswith("#"):
        transcription = transcription.split("\n\n", 1)[-1]
    return agent_c.extract_entities(doc_id, transcription)


def run_agent_d(corpus_name: str = "default") -> dict:
    """Agent D: Korpusanalyse."""
    return agent_d.analyse_corpus(corpus_name)


def run_agent_e() -> dict:
    """Agent E: Meta-Report."""
    return agent_e.generate_report()


def run_hot_folder() -> list[PipelineResult]:
    """Verarbeitet alle Dateien im Hot Folder."""
    config.ensure_dirs()
    results = []
    for fp in config.HOT_FOLDER.glob("*"):
        if fp.suffix.lower() in [".jpg", ".jpeg", ".png", ".tiff", ".webp", ".pdf"]:
            try:
                result = run_full_pipeline(fp)
                # Move to processed
                processed = config.PROCESSED_FOLDER / fp.name
                fp.rename(processed)
                result["moved_to"] = str(processed)
                results.append(result)   # #97: successes were never recorded
            except Exception as e:
                logger.error(f"[Orchestrator] Hot-folder Fehler bei {fp.name}: {e}")
                results.append({"doc_id": fp.stem, "error": str(e)})
    return results


def _append_errors_to_log(doc_id: str, errors: list) -> None:
    """Append ctx.errors to the persistent meta error log (META_LOG_PATH).

    The log is a JSON list of entries, one per pipeline run.
    Each entry is a dict with 'doc_id', 'timestamp', and 'errors'.
    Duplicate runs for the same doc_id append a new entry (not a merge).
    """
    log_path = config.META_LOG_PATH
    try:
        if log_path.exists():
            try:
                entries = json.loads(log_path.read_text(encoding="utf-8"))
            except Exception:
                entries = []
        else:
            entries = []
    except Exception:
        entries = []

    from datetime import datetime, timezone
    entries.append({
        "doc_id": doc_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "errors": errors,
    })
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(f"[Orchestrator] {len(errors)} error(s) written to {log_path}")


def _save_pipeline_result(doc_id: str, ctx: PipelineContext, *, from_runstate: bool = False):
    """Write <doc_id>_pipeline.json.

    When ``from_runstate=True`` (normal path, #225): the RunState at
    data/runs/<doc_id>.json is the authoritative record; pipeline.json is
    derived from it so it is always consistent with what actually ran.
    When ``from_runstate=False`` (legacy callers / back-compat): writes
    ctx.to_json() directly.
    """
    out = config.OUTPUTS_DIR / f"{doc_id}_pipeline.json"
    out.parent.mkdir(parents=True, exist_ok=True)

    pipeline: dict
    if from_runstate:
        try:
            from runstate import RunState, DONE, ERROR
            state = RunState.load(doc_id)
            # Derive the same field-shape that ctx.to_json() used to produce
            pipeline = {
                "doc_id": doc_id,
                "transcription": state.artifacts.get("transcription", ""),
                "description": state.artifacts.get("description", {}),
                "entities": state.artifacts.get("entities", {}),
                "errors": ctx.errors,
                # a_meta derived from RunState artifacts
                "a_meta": state.artifacts.get("a_meta", {}),
                # all OCR engine candidates (#234 P1-3)
                # RecognitionResult is a Pydantic model — serialise to dict
                "recognitions": [
                    r.model_dump() if hasattr(r, "model_dump") else r
                    for r in state.artifacts.get("recognitions", [])
                ],
            }
            if state.closest_reading:
                pipeline["closest_reading"] = state.closest_reading
            if state.source_url:
                pipeline["source_url"] = state.source_url
            # The holding (#383). The RunState's own value serves the re-derive
            # path (ingest._default_export), which comes with an empty ctx.
            _collection = ctx.collection or state.collection
            if _collection:
                pipeline["collection"] = _collection
            _where = "derived from RunState"
        except Exception as e:
            # Fallback: if RunState load fails for any reason, fall back to ctx
            logger.warning(f"[Orchestrator] RunState derive failed ({doc_id}), "
                           f"falling back to ctx.to_json(): {e}")
            pipeline = ctx.to_json()
            _where = "ctx fallback"
    else:
        # Legacy / back-compat path (e.g. direct callers)
        pipeline = ctx.to_json()
        _where = "ctx"

    # #595: the record says how many of its planned readings it was made from,
    # and a failed engine reading is an error OF THE DOCUMENT rather than a
    # field in a list entry nobody expands. Applied here, to the finished dict,
    # because this is the one point both write paths share — the normal path
    # builds the record from the RunState and the fallback from ctx.to_json(),
    # so anything derived inside either one would be absent from the other.
    # The missiven run that this is for went through the first.
    pipeline = ensemble_coverage.annotate(pipeline)

    with open(out, "w", encoding="utf-8") as f:
        json.dump(pipeline, f, ensure_ascii=False, indent=2)
    logger.info(f"[Orchestrator] Pipeline-Resultat ({_where}): {out}")

    # Persist errors to the persistent meta error log — the annotated list, so
    # the log and pipeline.json cannot disagree about what failed.
    _append_errors_to_log(doc_id, pipeline.get("errors") or [])
