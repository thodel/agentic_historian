"""
agent_a/model_selector.py — Kraken/HTR model selection based on Agent B metadata.

Given a source description (from Agent B / source_description.py), this module
ranks and selects the best-matching kraken model for transcription.

Agent B fields used for matching:
  - schrift / script      → script type (e.g. "Caroline minuscule", "Kursive", "Fraktur")
  - sprache / language    → ISO language code (e.g. "de", "la", "fr")
  - datierung / date      → century or year range (e.g. "14. Jh.", "1200-1250")
  - schreiber / scribe    → may carry dialect hints
  - ausstattung / layout  → book-hand vs. documentary
  - einband / binding     → archival context (not used for selection)
  - provienz / origin     → regional dialect hints
  - inhalt / content     → document type (charter, ledger, chronicle…)

Selection strategy:
  1. Exact script + language + century match   → score 1.0
  2. Script + language (century fuzzy)         → score 0.8
  3. Language + century (script fuzzy)         → score 0.6
  4. Script + century (language fuzzy)         → score 0.5
  5. Language only                             → score 0.4
  6. Script only                               → score 0.3
  7. Any partial match                         → score 0.1–0.2
  8. No match                                  → score 0.0 (use party / first available)

Usage:
  from agent_a.model_selector import select_kraken_model

  best_model = select_kraken_model(
      script="Caroline minuscule",
      lang="la",
      century=13,
  )
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from loguru import logger

import config
from agent_a.models import KRAKEN_MODELS, KRAKEN_MODELS_LIVE, KrakenModel


# ── Century utilities ─────────────────────────────────────────────────────────

CENTURY_ALIASES: dict[str, int] = {
    "10. jh": 10, "10. jahrhundert": 10,
    "11. jh": 11, "11. jahrhundert": 11,
    "12. jh": 12, "12. jahrhundert": 12,
    "13. jh": 13, "13. jahrhundert": 13,
    "14. jh": 14, "14. jahrhundert": 14,
    "15. jh": 15, "15. jahrhundert": 15,
    "16. jh": 16, "16. jahrhundert": 16,
    "17. jh": 17, "17. jahrhundert": 17,
    "18. jh": 18, "18. jahrhundert": 18,
    "19. jh": 19, "19. jahrhundert": 19,
    "20. jh": 20, "20. jahrhundert": 20,
    "mittelalter": 14,         # default medieval → 14th c
    "fruehneuzeit": 16,        # default early modern → 16th c
}


def parse_century(date_str: str) -> Optional[int]:
    """
    Extract a single integer century (1–21) from a date string.
    Handles: '14. Jh.', '13th century', '1200-1250', 'ca. 1350', '1803'.
    Returns the midpoint century for ranges.
    """
    s = date_str.lower().strip()
    # spelled-out century
    for alias, cent in CENTURY_ALIASES.items():
        if alias in s:
            return cent
    # explicit range: 1200-1250
    m = re.search(r"(\d{4})\s*[-–]\s*(\d{4})", s)
    if m:
        y1, y2 = int(m.group(1)), int(m.group(2))
        # Use the same +1 convention as the single-year branch below (the 1300s
        # are the 14th c.), so a range midpoint agrees with a single year.
        return int(round(((y1 // 100 + 1) + (y2 // 100 + 1)) / 2))
    # single year near a century
    m = re.search(r"\b(1\d)\d{2}\b", s)
    if m:
        return int(m.group(1)) + 1
    return None


def centuries_overlap(century: int, model_centuries: list[int]) -> bool:
    """Check if a document century overlaps with a model's training centuries."""
    if not model_centuries:
        return True  # unknown → assume broad
    # Exact or adjacent century
    return any(abs(c - century) <= 1 for c in model_centuries)


# ── Script / language normalisation ─────────────────────────────────────────

SCRIPT_ALIASES: dict[str, list[str]] = {
    "caroline": ["caroline minuscule", "carolingische minuscule", "caroline"],
    "textura": ["textura", "gotische textura", "textualis"],
    "schwabacher": ["schwabacher", "schwabacher type"],
    "kursive": ["kursive", "cursive", "kursiv"],
    "fraktur": ["fraktur", "blackletter"],
    "humanistisch": ["humanistische kursive", "humanistic cursive", "italic"],
    "rotunda": ["rotunda", "gotische rundschrift"],
    "bastarda": ["bastarda", "bastard script"],
    "unzial": ["unzial", "uncial"],
    "minuskel": ["minuskel", "minuscule"],
    "halbkursive": ["halbkursive", "half cursive"],
    "messbuchstaben": ["messbuchstaben", "lombardic"],
    "Printed": ["printed", "druck", "typo"],
    "antiqua": ["antiqua", "roman type"],
    "kurrent": ["kurrent", "deutsche kurrent"],
    "sütterlin": ["sütterlin", "suetterlin"],
}

#: The region a source comes from — the fifth routing criterion (#491 L0). The
#: vocabulary is deliberately coarse: it is the scorer key of #491/#110, and a
#: cell is only as good as the text behind it. Canonical value → what Agent B's
#: ``Provenienz`` or a description may say. Keep it the only region vocabulary.
REGION_ALIASES: dict[str, list[str]] = {
    "Swiss": ["schweiz", "swiss", "eidgenöss", "bern", "zürich", "zurich", "basel",
              "luzern", "st. gallen", "st.gallen", "sankt gallen", "aargau", "königsfelden",
              "thurgau", "solothurn", "freiburg i. ü", "fribourg", "graubünden", "wallis",
              "schaffhausen", "zug", "glarus", "appenzell"],
    "South German": ["süddeutsch", "south german", "schwaben", "swabia", "württemberg",
                     "konstanz", "constance", "bodensee", "oberrhein", "freiburg i. br",
                     "ulm", "reichenau", "st. blasien", "baden"],
    "Bavaria": ["bayern", "bavaria", "münchen", "munich", "augsburg", "regensburg",
                "nürnberg", "nuremberg", "franken", "franconia"],
    "Austrian": ["österreich", "austria", "wien", "vienna", "tirol", "tyrol", "salzburg",
                 "steiermark", "styria", "vorarlberg", "habsburg"],
    "Alsace": ["elsass", "alsace", "strassburg", "strasbourg", "colmar"],
    "Saxon": ["sachsen", "saxon", "leipzig", "dresden", "meissen", "wittenberg"],
    "North German": ["norddeutsch", "north german", "hamburg", "lübeck", "bremen",
                     "niedersachsen", "hanse", "westfalen", "westphalia"],
    "Rhineland": ["rheinland", "rhineland", "köln", "cologne", "mainz", "trier", "koblenz"],
}


def normalise_region(raw: str) -> Optional[str]:
    """The region a text names, canonicalised to ``REGION_ALIASES`` — or None.

    First match in table order wins; the table puts the Swiss cell first because
    that is where the corpora are. A region the table does not know is None, not
    the raw string: an unknown value would be a cell no scorer has.
    """
    if not raw:
        return None
    low = raw.lower()
    for canonical, aliases in REGION_ALIASES.items():
        if any(a in low for a in aliases):
            return canonical
    return None


LANG_ALIASES: dict[str, str] = {
    "deutsch": "de", "german": "de",
    "latein": "la", "latin": "la",
    "franzoesisch": "fr", "french": "fr",
    "italienisch": "it", "italian": "it",
    "spanisch": "es", "spanish": "es",
    "englisch": "en", "english": "en",
    "niederlaendisch": "nl", "dutch": "nl", "flemish": "nl",
    "tschechisch": "cs", "czech": "cs",
    "polnisch": "pl", "polish": "pl",
    "ungarisch": "hu", "hungarian": "hu",
    "arabisch": "ar", "arabic": "ar",
    "hebraeisch": "he", "hebrew": "he",
    "griechisch": "el", "greek": "el",
    "zyprisch": "el",      # Greek script, Cypriot content
    "syrisch": "syr", "syriac": "syr",
    "koptisch": "cop", "coptic": "cop",
    "urdu": "ur", "urdū": "ur",
    "hindi": "hi",
    "sanskrit": "sa",
    # Historical stages of German and Latin, spelled out. Substring matching below
    # would already resolve most of them via "deutsch"/"latein", but the manuscripts
    # this project reads ARE these stages, so they are named rather than inferred.
    # The former catch-all `"mittel": "de"` is gone: it could not tell
    # Mittelhochdeutsch (de) from Mittellatein (la), and its comment claimed Latin
    # while its value said German.
    "mittelhochdeutsch": "de", "middle high german": "de",
    "mittelniederdeutsch": "de", "middle low german": "de",
    "althochdeutsch": "de", "old high german": "de",
    "frühneuhochdeutsch": "de", "fruehneuhochdeutsch": "de",
    "early new high german": "de",
    "neuhochdeutsch": "de",
    "alemannisch": "de", "schweizerdeutsch": "de", "oberdeutsch": "de",
    "niederdeutsch": "de",
    "mittellatein": "la", "mittellateinisch": "la", "medieval latin": "la",
    "neulatein": "la", "kirchenlatein": "la",
    "altfranzösisch": "fr", "altfranzoesisch": "fr", "old french": "fr",
    "französisch": "fr",
}

# ISO codes we may legitimately be handed already-normalised.
_LANG_CODES: frozenset = frozenset(LANG_ALIASES.values())


# Scripts of the same family. A source described with the GENUS ("Kursive") and a
# model tagged with a SPECIES ("Kurrent") are not a mismatch — Deutsche Kurrent is
# a German cursive, and Sütterlin is a Kurrent variant.
#
# Live on tei (#358), Agent B called BAT_664 "Kursive" where an earlier run said
# "Kurrent". Same page, same models, and the ranking inverted: kraken-medieval_15_16
# (tagged "Humanistische Kursive", and whose output for this page is Japanese) took
# a full script match at 0.80, while catmus-medieval and every other Kurrent model
# was pushed to 0.15 by SCRIPT_MISMATCH. The penalty is what did the damage — not a
# missing match, an active demotion of the right models.
SCRIPT_FAMILIES: tuple[frozenset, ...] = (
    frozenset({"kursive", "halbkursive", "kurrent", "sütterlin", "humanistisch"}),
)


def scripts_related(a: str, b: str) -> bool:
    """True when two canonical script keys belong to the same family.

    Deliberately narrow: only the cursive family, where the genus/species relation
    is real. Textura and Rotunda are both gothic book hands but a model trained on
    one does produce garbage on the other, which is exactly what SCRIPT_MISMATCH
    exists to catch (#191).
    """
    return a != b and any(a in fam and b in fam for fam in SCRIPT_FAMILIES)


def normalise_scripts(raw: str) -> list[str]:
    """Every script a description declares, in the order they appear (#379).

    The same defect `normalise_langs` was written for, in the neighbouring
    field, and found separately. Agent B described `saa-0428` as
    *"Kursivschrift (Fraktur), schwarze Tinte"* — naming two hands in one
    breath — and `normalise_script` returned whichever alias it met first in a
    dict. Every model of the other hand then took `SCRIPT_MISMATCH`: not a
    missing reward but an **active demotion** of models the describer had just
    named.

    Three runs of those pages called the hand Kursive, then Fraktur, then
    Textura, and picked three unrelated model families. The descriptions are all
    defensible readings of a transitional 15th/16th-century Swiss chancery hand
    — palaeographers disagree about such hands too. The fault was never accuracy
    but that the pipeline took one reading as a fact and demoted the rest.

    So the type was wrong here as it was for language: what a description
    declares is a **ranked set**, the first named leading. `score_model` then
    treats an alternative the way `lang2` works — it keeps a model in
    contention without letting it outrank the leading reading.

    Overlapping aliases are resolved by position and length, as in
    `normalise_langs`, so "halbkursive" yields that and not also the "kursive"
    inside it.
    """
    s = (raw or "").lower().strip()
    if not s:
        return []
    for key, aliases in SCRIPT_ALIASES.items():
        if s in aliases:
            return [key]

    hits: list[tuple[int, int, str]] = []      # (position, -length, key)
    for key, aliases in SCRIPT_ALIASES.items():
        for alias in aliases:
            start = s.find(alias)
            while start != -1:
                hits.append((start, -len(alias), key))
                start = s.find(alias, start + 1)
    hits.sort()

    out: list[str] = []
    claimed: list[tuple[int, int]] = []
    for pos, neg_len, key in hits:
        end = pos + (-neg_len)
        if any(pos < c_end and c_start < end for c_start, c_end in claimed):
            continue                            # inside a longer alias already taken
        claimed.append((pos, end))
        if key not in out:
            out.append(key)
    # Nothing recognised: the raw string is the key, as before, so an
    # unknown-but-stated script still matches a model tagged the same way.
    return out or [s]


def normalise_script(raw: str) -> str:
    """The leading script a description declares, canonicalised.

    Kept because the run state, the Gate-1 card and the routing prior all carry
    one script string, and that string is the *leading* reading. The set lives
    in `normalise_scripts`, exactly as `normalise_langs` sits behind the single
    `lang` field.
    """
    found = normalise_scripts(raw)
    return found[0] if found else (raw or "").lower().strip()


def normalise_langs(raw: str) -> list[str]:
    """Every language a source declares, in the order they appear. May be empty.

    A cartulary is genuinely bilingual. Agent B described saa-0428 accurately as
    *"Deutsch und Latein, gemischt"* — German front matter, Latin charters — and
    ``normalise_lang`` collapsed that to ``"de"`` because the longest matching alias
    wins. The Latin models were then scored as a language mismatch on every page,
    and a Latin charter was read with a German Kurrent model while
    ``trocr-essoins-middle-latin`` sat unused in the pool (#375).

    A better tie-break would not help: preferring Latin would simply invert the
    error. The type was wrong — a source language is a set, not a value.

    Overlapping aliases are resolved by position and length, so
    "mittelhochdeutsch" yields ``de`` once rather than also matching the "deutsch"
    inside it.
    """
    s = (raw or "").lower().strip()
    if not s:
        return []
    if s in LANG_ALIASES:
        return [LANG_ALIASES[s]]
    if s in _LANG_CODES:
        return [s]

    hits: list[tuple[int, int, str]] = []      # (position, -length, code)
    for alias, code in LANG_ALIASES.items():
        start = s.find(alias)
        while start != -1:
            hits.append((start, -len(alias), code))
            start = s.find(alias, start + 1)
    hits.sort()

    out: list[str] = []
    claimed: list[tuple[int, int]] = []
    for pos, neg_len, code in hits:
        end = pos + (-neg_len)
        if any(pos < c_end and c_start < end for c_start, c_end in claimed):
            continue                            # inside a longer alias already taken
        claimed.append((pos, end))
        if code not in out:
            out.append(code)
    return out


# Function words that separate the languages this corpus actually mixes. These are
# used ONLY to disambiguate between languages the source already declares — never
# to detect a language nobody claimed. Guessing freely from 500-year-old HTR output,
# with its systematic misreadings, would invent evidence; choosing between two
# stated options is a much smaller claim.
_LANG_MARKERS: dict[str, frozenset] = {
    "de": frozenset({"und", "der", "die", "das", "von", "mit", "dem", "den", "ze",
                     "ist", "sol", "haben", "brief", "sind", "nach", "auch", "sich",
                     "als", "aber", "durch", "über", "vnd", "vnnd", "daz"}),
    "la": frozenset({"cum", "et", "ad", "per", "qui", "quod", "quae", "sito",
                     "iuxta", "anno", "domini", "item", "sunt", "est", "eius",
                     "atque", "sive", "prato", "modios", "conventum", "nostri"}),
    "fr": frozenset({"pour", "dans", "avec", "les", "une", "ledit", "icelui",
                     "lesquels", "aussi"}),
    "it": frozenset({"che", "della", "delle", "questo", "sono", "anche"}),
    "nl": frozenset({"ende", "van", "den", "dat", "heeft", "ende"}),
}

#: Below this share of the marker hits, the leader is not distinct enough to act on.
_LANG_MARGIN = 0.60
#: Fewer marker hits than this and the sample says nothing either way.
_LANG_MIN_HITS = 4


def detect_language(text: str, among: list) -> Optional[str]:
    """Which of the *declared* languages this text is mostly written in, or None.

    **A page is not a language.** In a cartulary the register can switch between
    sentences — a German entry quoting a Latin formula, a Latin charter naming
    German places and persons — and Agent B said as much about saa-0428:
    "überwiegend mittelhochdeutsche Formen, aber mit lateinischen Floskeln". Page
    granularity is a working approximation chosen because it is the unit the
    recognition pipeline already has, not because language changes by page (#375).

    So this deliberately answers a narrow question: given that the source declares
    e.g. {de, la}, which one dominates THIS page? It never proposes a language the
    source did not claim, and it returns None whenever the evidence is thin or the
    lead is slim — a wrong page language is worse than the order-level default,
    because it silently removes the right models from contention.

    Input is HTR output, so the markers are common function words that survive
    moderate misreading; a marker missed costs a hit, never a wrong answer.
    """
    if not text or len(among or []) < 2:
        return None
    words = re.findall(r"[a-zäöüàèéìòùæœ]+", text.lower())
    if not words:
        return None
    seen = set(words)
    hits = {code: len(seen & _LANG_MARKERS.get(code, frozenset()))
            for code in among if code in _LANG_MARKERS}
    total = sum(hits.values())
    if total < _LANG_MIN_HITS:
        return None                       # too little evidence to overrule the order
    best = max(hits, key=lambda c: hits[c])
    if hits[best] / total < _LANG_MARGIN:
        return None                       # the page is genuinely mixed — say nothing
    return best


def normalise_lang(raw: str) -> str:
    """Map a raw language description to an ISO 639-1 code, or ``""`` if unknown.

    The old fallback was ``s[:2]`` — a blind truncation. Agent B described a 15th c.
    Swiss manuscript as *"Mittelhochdeutsch"*, which is not an exact key, so the
    criteria came back ``lang="mi"``: Māori (#348).

    Returning ``""`` for an unrecognised input is the point of this rewrite. A
    wrong-but-well-formed code is worse than no code at all:

    - it **splits** a preference bucket, since #335 keys strengths on
      ``(script, century, lang)``. "de" and "mi" pages that belong together each
      stay below ``MIN_COMPARISONS``, so neither ever yields a prior.
    - it costs a real match score in ``score_model``, where a language mismatch is
      penalised rather than merely unrewarded.
    - unlike an empty value it looks valid, so nothing flags it. The 2-letter shape
      is exactly what makes it plausible.

    Matching order: exact alias, then an already-valid ISO code, then the longest
    matching alias as a substring — longest first so a compound is decided by its
    most specific part ("mittellatein" by "latein", never by a shorter accident).
    """
    s = (raw or "").lower().strip()
    if not s:
        return ""
    if s in LANG_ALIASES:
        return LANG_ALIASES[s]
    if s in _LANG_CODES:                               # already normalised
        return s
    for alias in sorted(LANG_ALIASES, key=len, reverse=True):
        if alias in s:
            return LANG_ALIASES[alias]
    return ""


# ── Score function ───────────────────────────────────────────────────────────

@dataclass
class ModelMatch:
    """A model together with its match score against query criteria."""
    model: KrakenModel
    score: float
    matched_on: list[str] = field(default_factory=list)
    reason: str = ""

    def __lt__(self, other: ModelMatch) -> bool:
        return self.score < other.score


# Script weights: exact match is the dominant signal; a known-script mismatch is
# penalised (not merely un-rewarded) so a wrong-script model is demoted below a
# script-agnostic pick. Tuned so script_exact > lang+century and a mismatch pulls
# a lang+century model below a correct-script one.
SCRIPT_EXACT = 0.6
#: An exact match on a script the description named *after* the leading one
#: (#379). Half the lead, which is the ratio `lang2` already has to `lang`
#: (0.15 to 0.3) — derived from the neighbouring field rather than invented,
#: because nothing here has been measured against ground truth.
#:
#: It happens to equal `SCRIPT_FUZZY`. Whether an exact match on a declared
#: alternative deserves more than a family relation to the leading one is a real
#: question and an unmeasured one, so the two are left equal rather than
#: separated by a number somebody made up.
SCRIPT_SECONDARY = 0.3
SCRIPT_FUZZY = 0.3
SCRIPT_MISMATCH = -0.35


def score_model(
    model: KrakenModel,
    *,
    script: Optional[str] = None,
    lang: Optional[str] = None,
    century: Optional[int] = None,
    document_type: Optional[str] = None,
) -> ModelMatch:
    """
    Score a single model against document criteria.
    Returns a ModelMatch with score (0.0–1.0) and explanation.
    """
    score = 0.0
    matched: list[str] = []
    reasons: list[str] = []

    norm_scripts = normalise_scripts(script) if script else []
    # `lang` may be a single code, a raw description, or a list of codes — a
    # bilingual source declares more than one (#375).
    if isinstance(lang, str):
        norm_langs = normalise_langs(lang)
    elif lang:
        norm_langs = [c for c in (normalise_lang(str(x)) for x in lang) if c]
    else:
        norm_langs = []

    # Script match — the strongest signal for HTR: a kraken model trained on the
    # wrong script produces garbage even when language/century agree. So an exact
    # script match dominates, and a KNOWN-script MISMATCH is penalised so a
    # wrong-script model can't win on lang+century alone (#191 follow-up: a
    # Textura model was picked for a cursive hand). When the script is unknown
    # (criteria has none), scoring is unchanged.
    # Script match — against EVERY script the description declares, the first
    # leading (#379). A description naming two hands ("Kursivschrift (Fraktur)")
    # used to yield whichever alias came first in a dict, and every model of the
    # other hand took SCRIPT_MISMATCH: an active demotion of models the
    # describer had just named. "Eligible" and "equal" are not the same thing
    # here either — the leading reading keeps its advantage, an alternative only
    # stays in contention.
    if norm_scripts and model.script:
        norm_model_script = normalise_script(model.script)
        if norm_scripts[0] == norm_model_script:
            score += SCRIPT_EXACT
            matched.append("script")
            reasons.append(f"script={model.script}")
        elif norm_model_script in norm_scripts[1:]:
            score += SCRIPT_SECONDARY
            matched.append("script2")
            reasons.append(f"script secondary: {model.script}")
        elif any(ns in norm_model_script
                 or norm_model_script in ns
                 or scripts_related(ns, norm_model_script)
                 for ns in norm_scripts):
            score += SCRIPT_FUZZY
            matched.append("script~")
            reasons.append(f"script fuzzy: {model.script}")
        else:
            score += SCRIPT_MISMATCH
            matched.append("script-mismatch")
            reasons.append(f"script mismatch: want {script}, model {model.script}")

    # Language match — the BEST match across every language the source declares.
    # A bilingual source must not have its second language scored as a mismatch:
    # saa-0428 is "Deutsch und Latein" and its Latin charters were read with a
    # German Kurrent model while a Middle Latin model sat unused (#375).
    if norm_langs and model.lang:
        # The FIRST declared language leads. #376 made every declared language score
        # identically, so a page confidently detected as German gained no ranking
        # advantage from that detection and a Latin model won it on a century match
        # (#375, live on saa-0428 001r). "Eligible" and "equal" are not the same
        # thing: a secondary language keeps a model in contention — even a Latin
        # charter names German persons — without letting it outrank the language the
        # page is actually written in.
        if model.lang == norm_langs[0]:
            score += 0.3
            matched.append("lang")
            reasons.append(f"lang={model.lang}")
        elif model.lang in norm_langs[1:]:
            score += 0.15
            matched.append("lang2")
            reasons.append(f"lang secondary: {model.lang}")
        elif any(nl in model.lang or model.lang in nl for nl in norm_langs):
            score += 0.10
            matched.append("lang~")
            reasons.append(f"lang fuzzy: {model.lang}")

    # Century match
    if century and model.centuries:
        if centuries_overlap(century, model.centuries):
            score += 0.2
            matched.append("century")
            reasons.append(f"centuries={model.centuries}")
        elif any(abs(c - century) <= 2 for c in model.centuries):
            score += 0.1
            matched.append("century~")
            reasons.append(f"centuries near {century}: {model.centuries}")

    # Document type heuristics (based on model notes)
    if document_type and model.notes:
        dtype = document_type.lower()
        notes = model.notes.lower()
        # Book manuscripts suit "catmus" models
        if "book" in dtype and "catmus" in notes and "catmus" in model.model_id:
            score += 0.1
        # Registers/charters suit specific models
        if any(k in dtype for k in ["register", "charter", "ledger", "urbar"]) \
           and "register" in notes:
            score += 0.1

    # Boost: known-good default medieval models always get a baseline
    if score == 0.0 and model.notes and ("medieval" in model.notes.lower() or "middle ages" in model.notes.lower()):
        score = 0.05  # baseline for unknown scripts that are at least medieval

    return ModelMatch(
        model=model,
        # Clamp to [0, 1]: a script mismatch may drive the raw score negative,
        # which should rank the model last — not exclude it (select_kraken_model
        # keeps score >= 0), so kraken still runs if every candidate mismatches.
        score=max(0.0, min(score, 1.0)),
        matched_on=matched,
        reason="; ".join(reasons) if reasons else "no match",
    )


# ── Public selector ──────────────────────────────────────────────────────────

#: A script candidate within this much confidence of the leading one is a close
#: runner-up (#775): its models stay in contention as a secondary script.
SCRIPT_ALT_MARGIN = 0.25


def close_script_candidates(element) -> list[str]:
    """The runners-up of a ranked Schrift (#775) within SCRIPT_ALT_MARGIN of the first."""
    cands = element.get("kandidaten") if isinstance(element, dict) else None
    if not isinstance(cands, list) or len(cands) < 2:
        return []
    top = cands[0].get("zuversicht") if isinstance(cands[0], dict) else None
    out = []
    for c in cands[1:]:
        if not isinstance(c, dict) or not c.get("schrift"):
            continue
        conf = c.get("zuversicht")
        if top is None or conf is None or top - conf <= SCRIPT_ALT_MARGIN:
            out.append(str(c["schrift"]))
    return out


@dataclass
class SourceCriteria:
    """
    Structured criteria derived from Agent B source description.
    Construct via SourceCriteria.from_agent_b() or directly.
    """
    script: Optional[str] = None        # e.g. "Caroline minuscule"
    lang: Optional[str] = None          # primary ISO code, e.g. "de", "la"
    #: Every language the source declares, primary first. A cartulary is genuinely
    #: bilingual ("Deutsch und Latein"), and collapsing that to `lang` alone scored
    #: the other language's models as a mismatch on every page (#375).
    langs: list = field(default_factory=list)
    century: Optional[int] = None       # integer 10–20
    date_raw: Optional[str] = None       # raw date string (e.g. "14. Jh.")
    document_type: Optional[str] = None # e.g. "charter", "ledger", "chronicle"
    region: Optional[str] = None        # e.g. "Bavaria", "Swiss", "Saxon
    notes: str = ""                     # full raw text of Agent B description

    @classmethod
    def from_agent_b(cls, description: str) -> "SourceCriteria":
        """
        Parse Agent B markdown/text description to extract selection criteria.
        Uses keyword extraction — lightweight, no LLM needed.
        """
        desc = description.lower()

        # Extract language. The FULL set, not the first hit: a source described as
        # "Deutsch und Latein" declares two, and keeping only one scored the other's
        # models as a mismatch on every page (#375).
        langs = normalise_langs(desc)
        lang = langs[0] if langs else None

        # Extract script
        script = None
        for kw, canonical in SCRIPT_ALIASES.items():
            if kw in desc:
                script = kw  # store the canonical key (matches from_source_json)
                break

        # Extract century / date
        century = None
        # Check for "14. jh", "15. jahrhundert", etc.
        for alias, cent in CENTURY_ALIASES.items():
            if alias in desc:
                century = cent
                break
        if century is None:
            # Year range like "1300–1350"
            m = re.search(r"(\d{4})\s*[-–]\s*(\d{4})", description)
            if m:
                y1, y2 = int(m.group(1)), int(m.group(2))
                century = int(round((y1 / 100 + y2 / 100) / 2))
            else:
                # Single year
                m = re.search(r"\b(1\d)\d{2}\b", description)
                if m:
                    century = int(m.group(1)) + 1

        # Document type keywords
        doc_type = None
        doc_keywords = {
            "urbar": "urbarium",
            "Zinsregister": "register",
            "steuerregister": "register",
            "lehenbuch": "register",
            "chronik": "chronicle",
            "diplom": "charter",
            "urkunde": "charter",
            "brief": "letter",
            "protokoll": "protocol",
            "rechnung": "ledger",
            "inventar": "inventory",
            "testament": "testament",
            "foliant": "book",
            "codex": "book",
            "handschrift": "book",
        }
        for kw, dtype in doc_keywords.items():
            if kw in desc:
                doc_type = dtype
                break

        return cls(
            script=script,
            lang=lang,
            langs=langs,
            century=century,
            date_raw=description,
            document_type=doc_type,
            region=normalise_region(description),
            notes=description,
        )

    @classmethod
    def from_source_json(cls, source_json: dict,
                          fallback_description: str = "") -> "SourceCriteria":
        """
        Parse the structured Ad-Fontes source_json dict returned by Agent B.

        Each element has the shape ``{ "wert": "...", "unsicher": bool }``.
        Unwrap the ``wert`` wrapper automatically.

        Falls back to ``fallback_description`` for any field that is missing
        or null in the JSON — so nothing regresses when a field can't be read.
        """
        def _unwrap(val):
            if val is None:
                return None
            if isinstance(val, dict):
                return val.get("wert") or None
            return str(val) if val else None

        def _century_from_wert(wert):
            if not wert:
                return None
            return parse_century(wert)

        # Schrift -> script. With a ranked list (#775) the close runners-up join
        # the leading reading as alternatives, which score_model keeps in
        # contention without letting them outrank it (#379); a distant one does
        # not. A pinned Schrift carries no list.
        script_raw = _unwrap(source_json.get("Schrift"))
        script = normalise_script(script_raw) if script_raw else None
        ranked = [script] + [normalise_script(a) for a in
                             close_script_candidates(source_json.get("Schrift"))]
        ranked = list(dict.fromkeys(r for r in ranked if r))
        if script and len(ranked) > 1:
            # The form score_model reads as a ranked set: the first leads.
            script = "; ".join(ranked)

        # Sprache -> lang
        lang_raw = _unwrap(source_json.get("Sprache"))
        langs = normalise_langs(lang_raw) if lang_raw else []
        lang = langs[0] if langs else None

        # Datierung -> century
        dat_raw = _unwrap(source_json.get("Datierung"))
        century = _century_from_wert(dat_raw)

        # Document type (from Inhalt element, lightweight keyword scan)
        inhalt_raw = _unwrap(source_json.get("Inhalt"))
        doc_type = None
        if inhalt_raw:
            inhalt_lower = inhalt_raw.lower()
            doc_keywords = {
                "urbar": "urbarium", "zinsregister": "register",
                "steuerregister": "register", "lehenbuch": "register",
                "chronik": "chronicle", "diplom": "charter",
                "urkunde": "charter", "brief": "letter",
                "protokoll": "protocol", "rechnung": "ledger",
                "inventar": "inventory", "testament": "testament",
                "foliant": "book", "codex": "book", "handschrift": "book",
            }
            for kw, dtype in doc_keywords.items():
                if kw in inhalt_lower:
                    doc_type = dtype
                    break

        # Provenienz -> region (#491 L0). Provenance, not Aufbewahrungsort: a
        # Bernese charter kept in Berlin is still Swiss writing.
        region = normalise_region(_unwrap(source_json.get("Provenienz")) or "")

        fb = cls.from_agent_b(fallback_description) if fallback_description else None

        return cls(
            script=script if script is not None else (fb.script if fb else None),
            lang=lang if lang is not None else (fb.lang if fb else None),
            langs=langs or (list(getattr(fb, 'langs', []) or []) if fb else []),
            century=century if century is not None else (fb.century if fb else None),
            date_raw=dat_raw or (fb.date_raw if fb else ""),
            document_type=doc_type if doc_type is not None else (fb.document_type if fb else None),
            region=region if region is not None else (fb.region if fb else None),
            notes=fallback_description,
        )

    @classmethod
    def from_agent_b_and_json(cls, source_description: str,
                                source_json) -> "SourceCriteria":
        """
        Build SourceCriteria preferring Agent B's structured ``source_json``,
        falling back to the markdown ``source_description`` scan for any
        missing or empty field.

        Call this from both Phase-3 kraken selection and RunState persistence.
        """
        if source_json:
            return cls.from_source_json(source_json, fallback_description=source_description)
        return cls.from_agent_b(source_description)


def select_kraken_model(
    criteria: SourceCriteria,
    *,
    top_k: int = 3,
    require_score_above: float = 0.0,
) -> list[ModelMatch]:
    """
    Select the best-matching kraken models for given source criteria.

    Args:
        criteria:        SourceCriteria derived from Agent B description
        top_k:           Return top N candidates (descending score)
        require_score_above: Minimum score threshold (0.0–1.0)

    Returns:
        Sorted list of ModelMatch (best first). Empty if no models match.
    """
    # When the gateway registry is populated it is AUTHORITATIVE: select only
    # from models the gateway actually serves, so the chosen model_id is always
    # runnable via /ocr. The static table is the offline fallback used only when
    # the gateway is unreachable (live registry empty). Selecting from a union of
    # the two previously let a static-only entry win — e.g. a Zenodo id the
    # gateway doesn't serve — and /ocr then returned 0 chars (#191).
    if KRAKEN_MODELS_LIVE:
        registry: dict[str, KrakenModel] = dict(KRAKEN_MODELS_LIVE)
    else:
        registry = dict(KRAKEN_MODELS)

    if not registry:
        logger.warning("[model_selector] KRAKEN_MODELS and KRAKEN_MODELS_LIVE are both empty")
        return []

    scored = []
    for m in registry.values():
        match = score_model(
            m,
            script=criteria.script,
            lang=(criteria.langs or criteria.lang),
            century=criteria.century,
            document_type=criteria.document_type,
        )
        if match.score >= require_score_above:
            scored.append(match)

    # Additive routing prior from historian feedback (#155). Flag-gated so the
    # default is byte-identical scoring; the prior is itself capped below a full
    # script match (0.4) inside get_prior, so it can only break near-ties.
    if getattr(config, "ENABLE_ROUTING_PRIOR", False) and scored:
        from agent_a.routing_prior import get_prior
        priors = get_prior(criteria.script, criteria.century, criteria.lang,
                           [mm.model.model_id for mm in scored])
        for mm in scored:
            bonus = priors.get(mm.model.model_id, 0.0)
            if bonus:
                mm.score += bonus
                mm.matched_on.append("prior")

    scored.sort(key=lambda x: x.score, reverse=True)

    if scored:
        best = scored[0]
        logger.info(
            f"[model_selector] Best match: {best.model.name} "
            f"(score={best.score:.2f}, {best.reason})"
        )

    return scored[:top_k]


def select_best_kraken_model(
    description: str | SourceCriteria,
    **kwargs,
) -> Optional[KrakenModel]:
    """
    Convenience: pass raw Agent B text, get the single best model or None.
    """
    if isinstance(description, str):
        criteria = SourceCriteria.from_agent_b(description)
    else:
        criteria = description

    matches = select_kraken_model(criteria, **kwargs)
    return matches[0].model if matches else None

# ── TrOCR / HF model selection ───────────────────────────────────────────────


def _score_tocr_model(
    model,
    lang: Optional[str] = None,
    century: Optional[int] = None,
) -> tuple[float, str]:
    """
    Score an HFModel for TrOCR selection.

    Only attributes available on HFModel are used: lang, task, requires_line_images.
    Score is 0.0–1.0 with a reason string.
    """
    score = 0.0
    reasons: list[str] = []

    # Language match (primary signal for TrOCR — it is script-specific). Accepts a
    # set: a bilingual source keeps both languages' models eligible (#375).
    _langs = ([lang] if isinstance(lang, str) else list(lang or []))
    _langs = [str(x).lower() for x in _langs if x]
    if _langs and model.lang:
        ml = model.lang.lower()
        if ml == _langs[0]:
            score += 0.6
            reasons.append(f"lang={model.lang}")
        elif ml in _langs[1:]:
            # Eligible, not equal — see the kraken branch. On saa-0428 this is the
            # difference between a German page keeping its German model and losing
            # it to a Middle Latin one on a century tie-break.
            score += 0.3
            reasons.append(f"lang secondary: {model.lang}")
        elif ml == "mul":
            score += 0.3  # multilingual model
            reasons.append("lang=mul (multilingual)")

    # Task filter: must be line-level OCR
    if model.task in ("line-ocr", "htr"):
        score += 0.2
        reasons.append(f"task={model.task}")

    # Century alignment via model notes/name (best-effort heuristic)
    model_str = (model.name + " " + model.notes).lower()
    if century:
        if str(century) in model_str or f"xvi{xvii_century_symbol(century)}" in model_str:
            score += 0.2
            reasons.append(f"century={century}")

    reason = ", ".join(reasons) if reasons else "generic match"
    return score, reason


def xvii_century_symbol(c: int) -> str:
    """Return the century number in Roman numerals (XIII, XIV, XV, XVI, XVII...)."""
    return {13: "xiii", 14: "xiv", 15: "xv", 16: "xvi", 17: "xvii",
            18: "xviii", 19: "xix", 20: "xx"}.get(c, str(c))


@dataclass
class _ModelMatchHF:
    """Ad-hoc match result for HFModel/Trocr selection (compatible interface with ModelMatch)."""
    model: any
    score: float
    matched_on: list[str]
    reason: str


def select_tocr_model(
    criteria: SourceCriteria,
    *,
    top_k: int = 3,
    require_score_above: float = 0.0,
) -> list:
    """
    Select the best-matching TrOCR (line-level HF) models for given criteria.

    Returns sorted list of _ModelMatchHF (best first).
    """
    from agent_a.models import HF_MODELS

    scored = []
    for m in HF_MODELS.values():
        if m.task not in ("line-ocr", "htr"):
            continue

        sc, reason = _score_tocr_model(m, lang=(criteria.langs or criteria.lang),
                                       century=criteria.century)
        if sc >= require_score_above:
            scored.append(_ModelMatchHF(
                model=m,
                score=sc,
                matched_on=reason.split(", ") if reason else [],
                reason=reason,
            ))

    # The same additive prior the kraken selector applies (#155), which this
    # selector never had (#953): the first bucket to reach n>=10 was won by a
    # TrOCR model 15.5/15.5, and its strength reached no selection. Same cap,
    # same guarantee — a nudge below a script match, never an override.
    if getattr(config, "ENABLE_ROUTING_PRIOR", False) and scored:
        from agent_a.routing_prior import get_prior
        priors = get_prior(criteria.script, criteria.century, criteria.lang,
                           [mm.model.model_id for mm in scored])
        for mm in scored:
            bonus = priors.get(mm.model.model_id, 0.0)
            if bonus:
                mm.score += bonus
                mm.matched_on.append("prior")

    scored.sort(key=lambda x: x.score, reverse=True)

    if scored:
        best = scored[0]
        logger.info(
            f"[model_selector/trocr] Best match: {best.model.name} "
            f"(score={best.score:.2f}, {best.reason})"
        )

    return scored[:top_k]


def select_party_model(
    criteria: SourceCriteria,
    *,
    top_k: int = 1,
    require_score_above: float = 0.0,
) -> list:
    """
    Select the best-matching Party/PARY HTR model.

    Party is a single model (zenodo:20642057) with broad coverage.
    Returns a 0–1 ModelMatch list.
    """
    from agent_a.models import KRAKEN_MODELS

    party = None
    for m in KRAKEN_MODELS.values():
        if "20642057" in (m.model_id or ""):
            party = m
            break

    if party is None:
        logger.warning("[model_selector/party] Party model not found in KRAKEN_MODELS")
        return []

    match = score_model(
        party,
        script=criteria.script,
        lang=criteria.lang,
        century=criteria.century,
        document_type=criteria.document_type,
    )
    if match.score >= require_score_above:
        logger.info(
            f"[model_selector/party] Match: {match.model.name} "
            f"(score={match.score:.2f}, {match.reason})"
        )
        return [match]
    return []


# ── Unified factory ──────────────────────────────────────────────────────────

SUPPORTED_ENGINES = {
    "kraken": select_kraken_model,
    "trocr":  select_tocr_model,
    "party":  select_party_model,
}


def select_best(
    engine: str,
    criteria: SourceCriteria | str,
    *,
    top_k: int = 1,
    require_score_above: float = 0.0,
) -> list[ModelMatch]:
    """
    Unified entry point for engine model selection.

    Parameters
    ----------
    engine : "kraken" | "trocr" | "party"
    criteria : SourceCriteria instance or raw description string
    top_k : number of candidates to return
    require_score_above : minimum score threshold

    Returns
    -------
    Sorted list[ModelMatch] (best first). Empty if engine is unknown or
    no model meets the score threshold.
    """
    if isinstance(criteria, str):
        criteria = SourceCriteria.from_agent_b(criteria)

    selector = SUPPORTED_ENGINES.get(engine)
    if selector is None:
        logger.warning(f"[model_selector] Unknown engine '{engine}' — returning []")
        return []

    return selector(criteria, top_k=top_k, require_score_above=require_score_above)


# ── RecognitionResult dataclass ─────────────────────────────────────────────

from pydantic import BaseModel, Field


class RecognitionResult(BaseModel):
    """
    The output of a single OCR/HTR engine on one image.

    Stored in PipelineContext.recognitions so all candidates survive to the
    CER evaluation harness (#234 P1-3) and the reconciliation layer can
    inspect every candidate before picking the best.

    Pydantic BaseModel so it serialises to JSON automatically when stored
    in RunState.artifacts and written to pipeline.json.
    """

    engine:       str = ""            # "vlm" | "kraken" | "trocr" | "party" | "hf"
    model_id:     str = ""            # canonical model identifier
    text:         str = ""
    confidence:   float = 0.0
    error:        str = ""
    timing_ms:    int | None = None   # #595: None = not measured, never 0
    segmented_by: str | None = None   # "kraken-blla" when auto-segment was used
    page:         str = ""            # source page filename (#284) — a multi-page
                                      # order yields N engines × M pages of
                                      # candidates; without this the published
                                      # exports can't be attributed to a page.
