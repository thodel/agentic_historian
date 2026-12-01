"""Reading a page through an external model API (`external_atr`).

It is a second recogniser beside `gateway_recogniser`, which is all it has to
be: `atr_batch`'s recogniser is `Callable[[Path, str], object]` and every field
of the result is read with `getattr(..., default)`. So it inherits resumability
by presence, the outage circuits, `--keys-from` and `--letters-from`.

Three things it records that a transcription alone would not, and each has a
test here because each was a known way to be wrong:

- **truncation**, because a page that hits the output ceiling comes back as an
  ordinary success that stops mid-sentence — the first hazard the MCP server's
  own instructions name;
- **which prompt**, because two readings of one page under different prompts are
  different measurements and a comparison that cannot tell them apart is not
  one;
- **what it cost**, because a run against a metered API that cannot say what it
  spent is a run nobody can authorise a second time.

And one it refuses to invent: line geometry. There are no polygons in a chat
completion, so `lines` is empty rather than one line per newline, which would
look like segmentation and be nothing of the kind.
"""

import sys
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

import external_atr as ex                     # noqa: E402


# ── the versioned prompt ─────────────────────────────────────────────────────

def test_the_shipped_prompt_loads_and_has_a_digest():
    text, digest = ex.load_prompt()

    assert "palaeographer" in text
    assert len(digest) == 8


def test_the_same_prompt_gives_the_same_digest():
    assert ex.load_prompt()[1] == ex.load_prompt()[1]


@pytest.mark.parametrize("name", ["../config.py", "/etc/passwd",
                                  "sub/p.md", ".hidden"])
def test_a_prompt_is_named_not_pathed(name):
    """A prompt that can come from anywhere is one no record can identify, and
    the record is the point."""
    with pytest.raises(ValueError):
        ex.load_prompt(name)


def test_a_missing_prompt_says_which_ones_exist():
    with pytest.raises(FileNotFoundError) as exc:
        ex.load_prompt("nope.md")

    assert "lassberg_atr.md" in str(exc.value)


# ── what the answer becomes ──────────────────────────────────────────────────

class _Msg:
    def __init__(self, content):
        self.content = content


def test_plain_mode_takes_the_text_as_it_is():
    assert ex._answer(_Msg("  Eppishausen am 21 Januar  "), False) == (
        "Eppishausen am 21 Januar", "")


def test_structured_mode_splits_the_two_fields():
    msg = _Msg('{"diplomatic": "H. v. L.", "normalized": "Herr von Laßberg"}')

    assert ex._answer(msg, True) == ("H. v. L.", "Herr von Laßberg")


def test_prose_where_json_was_asked_for_keeps_the_reading():
    """The model has still read the page. Losing that to a parse error would be
    worse than keeping it without the normalisation — and it is logged."""
    assert ex._answer(_Msg("Eppishausen am 21 Januar"), True) == (
        "Eppishausen am 21 Januar", "")


def test_a_structured_answer_without_the_optional_field_is_fine():
    assert ex._answer(_Msg('{"diplomatic": "x"}'), True) == ("x", "")


# ── the reading ──────────────────────────────────────────────────────────────

def test_it_invents_no_line_geometry():
    """There are no polygons in a chat completion. One line per newline would
    look like segmentation and be nothing of the kind."""
    assert ex.Reading(text="a\nb\nc").lines == []


def test_the_fields_are_the_runners_own():
    """So `atr_batch._result_payload` and every report work unchanged."""
    r = ex.Reading()
    for name in ("text", "lines", "confidence", "engine", "timing_ms",
                 "truncated", "service_version"):
        assert hasattr(r, name)


# ── what a run cost ──────────────────────────────────────────────────────────

def test_spend_accumulates_across_pages():
    spend = ex.Spend()
    spend.add(ex.Reading(prompt_tokens=1700, completion_tokens=900))
    spend.add(ex.Reading(prompt_tokens=1700, completion_tokens=1100))

    assert spend.calls == 2
    assert spend.prompt_tokens == 3400 and spend.completion_tokens == 2000
    assert "2 call(s)" in str(spend)


def test_spend_is_safe_for_the_concurrent_runner():
    """The batch reads pages concurrently, so the tally is locked."""
    import threading

    spend = ex.Spend()
    def _add():
        for _ in range(200):
            spend.add(ex.Reading(prompt_tokens=1, completion_tokens=1))
    threads = [threading.Thread(target=_add) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert spend.calls == 800 and spend.prompt_tokens == 800


# ── the key, which must never reach a command line ───────────────────────────

def test_without_a_key_it_refuses_before_any_call(monkeypatch):
    monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "")

    with pytest.raises(RuntimeError) as exc:
        ex.openai_recogniser()

    assert "GEMINI_API_KEY" in str(exc.value)
    assert "ps" in str(exc.value)             # and why not on the command line


def test_the_image_becomes_a_data_uri(tmp_path):
    page = tmp_path / "p.jpg"
    page.write_bytes(b"\xff\xd8\xff\xd9")

    assert ex._image_url(page).startswith("data:image/jpeg;base64,")


def test_a_tiff_is_labelled_as_one(tmp_path):
    page = tmp_path / "p.tif"
    page.write_bytes(b"II*\x00")

    assert ex._image_url(page).startswith("data:image/tiff;base64,")


# ── the preflight, which moved rather than disappearing ──────────────────────
#
# 2026-10-10: the first external dry run was refused by the *gateway's*
# preflight — "gemini-3.8-flash is not in /models" — because that check asks
# idhefix about a model that lives at Google. Skipping it was the wrong fix. A
# model id nobody serves still makes every page take the same 404, and here the
# successes are billed too: a typo naming a real but wrong model spends money on
# the wrong measurement.

class _Model:
    def __init__(self, mid):
        self.id = mid


class _Client:
    def __init__(self, ids, raises=None):
        self._ids, self._raises = ids, raises
        self.models = self

    def list(self):
        if self._raises:
            raise self._raises
        return [_Model(i) for i in self._ids]


@pytest.fixture
def api(monkeypatch):
    def _install(ids, raises=None):
        import openai
        monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "k")
        monkeypatch.setattr(openai, "OpenAI",
                            lambda **kw: _Client(ids, raises))
    return _install


def test_a_listed_model_passes(api):
    api(["gemini-3.8-flash", "gemini-2.5-pro"])

    v = ex.preflight("gemini-3.8-flash")

    assert v.listed is True and not v.refused
    assert "ok" in v.line


def test_an_unlisted_model_is_refused_and_shows_what_exists(api):
    api(["gemini-2.5-pro", "gemini-3-flash-preview"])

    v = ex.preflight("gemini-9.9-imaginary")

    assert v.refused
    assert "gemini-2.5-pro" in v.line
    assert "404" in v.line


def test_a_prefixed_id_counts_as_listed(api):
    """Some surfaces list `models/gemini-…`; the exact id is named back."""
    api(["models/gemini-3.8-flash"])

    v = ex.preflight("gemini-3.8-flash")

    assert v.listed is True
    assert "models/gemini-3.8-flash" in v.detail


def test_an_api_that_cannot_be_asked_is_not_a_refusal(api):
    """The network may be slow and the pages are still worth trying — which is
    how the gateway's own probe behaves."""
    api([], raises=RuntimeError("timed out"))

    v = ex.preflight("gemini-3.8-flash")

    assert v.listed is None and not v.refused
    assert "trying anyway" in v.line


def test_no_key_is_a_refusal_not_an_unknown(monkeypatch):
    """Without a key nothing can run, and saying "trying anyway" would spend a
    page to discover it."""
    monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "")

    assert ex.preflight("gemini-3.8-flash").refused


# ── the strict prompt, and why it is a second file ───────────────────────────
#
# The first measured run produced text that is not on the page: a preamble,
# invented structure labels, Markdown. The fix is a prompt, and a *new* one:
# editing `lassberg_atr.md` would change the digest that identifies the run
# already measured under it, and then the two could not be compared — which was
# the whole reason the digest is recorded.

def test_the_strict_prompt_is_a_separate_file_with_its_own_digest():
    plain, plain_digest = ex.load_prompt("lassberg_atr.md")
    strict, strict_digest = ex.load_prompt("lassberg_atr_strict.md")

    assert plain_digest != strict_digest
    assert plain_digest == "092fb6b0"          # what the pilot measured
    assert plain != strict


@pytest.mark.parametrize("forbidden", [
    "Here is the transcription",               # the preamble it wrote
    "[Anrede:]", "[Text:]", "[Oben rechts:]",  # the labels it invented
    "~~strikethrough~~",                       # the markup it invented
])
def test_the_strict_prompt_names_what_the_run_actually_did(forbidden):
    """Each rule answers one observed behaviour rather than a general wish."""
    assert forbidden in ex.load_prompt("lassberg_atr_strict.md")[0]


def test_it_narrows_the_illegibility_mark_to_a_word():
    """The original's wording let `[...]` swallow whole lines, which is exactly
    where the invented German appeared."""
    text = ex.load_prompt("lassberg_atr_strict.md")[0]

    assert "[...] for a single word you cannot read" in text
    assert "Not for a line" in text


def test_both_prompts_keep_the_palaeographic_framing():
    """It is the useful half of the original and survives unchanged."""
    for name in ("lassberg_atr.md", "lassberg_atr_strict.md",
                 "lassberg_atr_strict2.md"):
        assert "palaeographer" in ex.load_prompt(name)[0]


# ── what the 300-page run showed the strict prompt had wrong ─────────────────
#
# Measured 2026-10-10/11. The format discipline held over 300 pages, and 21 of
# the 28 pages it answered with nothing were blank versos, where nothing *is*
# the transcription. The other 7 are two failures of one sentence: `An empty
# page is an empty answer` was its only statement about emptiness, so the model
# applied it to two *written* pages and to three pages carrying a library stamp
# or an archivist's docket — text the prompt never said was text.
#
# A third file again, because `03c5a660` is what read those 300 pages.

def test_the_variant_is_a_third_file_with_its_own_digest():
    first, first_digest = ex.load_prompt("lassberg_atr_strict.md")
    second, second_digest = ex.load_prompt("lassberg_atr_strict2.md")

    assert first_digest == "03c5a660"          # what the 300-page run measured
    assert second_digest != first_digest
    assert second != first


def test_the_variant_keeps_the_output_discipline_that_held():
    """The 300 pages showed these four rules working; they survive verbatim."""
    first = ex.load_prompt("lassberg_atr_strict.md")[0]
    second = ex.load_prompt("lassberg_atr_strict2.md")[0]

    for rule in ("No preamble", "[Anrede:]", "No Markdown",
                 "Keep the line breaks of the page",
                 "[...] for a single word you cannot read",
                 "[durchgestrichen: word]", "[einfügung: word]"):
        assert rule in first and rule in second


def test_an_empty_answer_now_asserts_a_blank_leaf():
    """The ambiguity is the defect: an empty answer meant both "this leaf is
    blank" and "I would rather not write this page out", and a reader of the
    corpus cannot tell which. Two written pages were lost inside the second
    meaning."""
    text = ex.load_prompt("lassberg_atr_strict2.md")[0]

    assert "for a leaf with no writing on it" in text
    assert "do not give one for a page that is\nwritten" in text
    assert "a page you find hard is still transcribed" in text


def test_a_decline_is_recorded_rather_than_looking_blank():
    """The run also produced a column of 24 `[...]` for one page, which is the
    other way of declining — and the one that inflates a character count."""
    text = ex.load_prompt("lassberg_atr_strict2.md")[0]

    assert "[unlesbar] alone on a line" in text
    assert "Once, not a column of [...]" in text


@pytest.mark.parametrize("mark", ["[stempel: text]", "[fremde hand: text]"])
def test_what_is_on_the_leaf_but_not_in_the_letter_has_a_mark(mark):
    """Three of the five lost pages carried only a library stamp or a docket.
    Marked rather than plain, so it can be stripped before anything is scored:
    an unlabelled "Schillermuseum 11551" inside a transcription is worse than
    no stamp at all."""
    assert mark in ex.load_prompt("lassberg_atr_strict2.md")[0]


def test_it_refuses_the_prose_that_the_other_prompt_wrote_about_blank_pages():
    """21 of 28 "empty" pages were blank versos that the original prompt
    answered with a description of the paper — show-through, a watermark, fold
    lines. That is what the column `empty` was being compared against."""
    text = ex.load_prompt("lassberg_atr_strict2.md")[0]

    assert "showing through from the other side" in text
    assert "watermark" in text
    assert "never write a\nsentence saying that a page is blank" in text.lower()


def test_the_variant_adds_no_mark_it_cannot_point_at_a_page_for():
    """Every mark in this prompt answers something a measured run produced. A
    closed set is the point: the first strict prompt exists because silence on
    deletions had the model inventing `~~strikethrough~~` per page."""
    text = ex.load_prompt("lassberg_atr_strict2.md")[0]
    marks = {line[2:].split("]")[0] + "]"
             for line in text.splitlines() if line.startswith("- [")}

    assert marks == {"[...]", "[durchgestrichen: word]", "[einfügung: word]",
                     "[stempel: text]", "[fremde hand: text]", "[unlesbar]"}


# ── reasoning tokens are output tokens ───────────────────────────────────────
#
# 2026-10-10: `Basel__lassberg-letter-1743__PA 82a B 9_Seite_027` read complete
# at 1592 characters under one prompt and came back `truncated` at 1153 under a
# longer one — and 1153 characters are nowhere near an 8192-token ceiling, so
# something else had spent it. Reasoning tokens are billed as output and spent
# against max_tokens, and transcribing what is on a page is not a reasoning
# task: the budget goes nowhere, and the page it eats is the page that stops
# mid-sentence.

def test_the_default_is_low_rather_than_the_models_own():
    assert ex.config.GEMINI_REASONING == "low"


@pytest.mark.parametrize("level", list(ex.REASONING_LEVELS))
def test_each_documented_level_is_accepted(level, monkeypatch):
    monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "k")
    import openai
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: object())

    assert ex.openai_recogniser(reasoning=level) is not None


def test_a_typo_is_caught_before_the_run_starts(monkeypatch):
    """The API decides what it serves — this only stops a typo costing a page."""
    monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "k")

    with pytest.raises(ValueError) as exc:
        ex.openai_recogniser(reasoning="lowish")

    assert "lowish" in str(exc.value)
    assert "the API decides" in str(exc.value)


def test_an_empty_level_leaves_the_models_own_default(monkeypatch):
    """Sending nothing is a real choice and has to stay reachable."""
    monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "k")
    import openai
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: object())

    assert ex.openai_recogniser(reasoning="") is not None


def test_the_record_names_the_thinking_level():
    """Two readings of one page under different settings are different
    measurements, so the record has to tell them apart."""
    r = ex.Reading(service_version="gemini-3.8-flash@prompt-03c5a660+think-low")

    assert "think-low" in r.service_version


# ── a cut-off page is worth re-reading when something changed ────────────────
#
# `is_complete` counted a truncated page as read, so presence-resume filed it as
# done and the obvious remedy — raise the ceiling, run it again — did nothing to
# exactly those pages. Three of the first thirteen pages of the 300-page run
# were cut off this way.
#
# The fix is not "always re-read": identical settings mean the same outcome, and
# a metered API would be paid twice for it. So the recogniser declares what
# produced a reading, and only a change re-opens the page.

def test_the_recogniser_declares_what_produced_a_reading(monkeypatch):
    monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "k")
    import openai
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: object())

    r = ex.openai_recogniser(reasoning="low", max_tokens=8192)

    assert r.settings == "prompt-092fb6b0+think-low|max8192"


def test_the_settings_change_with_each_thing_that_matters(monkeypatch):
    monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "k")
    import openai
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: object())

    seen = set()
    for kw in ({},
               {"reasoning": "high"},                      # what ate the budget
               {"max_tokens": 32768},                      # the ceiling
               {"prompt": "lassberg_atr_strict.md"},       # the prompt
               {"structured": True}):                      # the schema
        args = {"reasoning": "low", "max_tokens": 8192, **kw}
        seen.add(ex.openai_recogniser(**args).settings)

    assert len(seen) == 5


def test_the_models_own_default_is_recorded_as_such(monkeypatch):
    """"Thinking at whatever the model does" is a state, not an absence — a page
    cut off under it must be re-read once a level is set."""
    monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "k")
    import openai
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: object())

    assert "think-default" in ex.openai_recogniser(reasoning="",
                                                   max_tokens=8192).settings


# ── why a model stopped (27.10.: Flash answered written pages with nothing) ──

def test_the_finish_reason_is_recorded(monkeypatch, tmp_path):
    from types import SimpleNamespace

    import openai
    answers = iter([("", "content_filter", 0), ("Item", "stop", 3)])

    def create(**body):
        text, why, n = next(answers)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=text), finish_reason=why)],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=n))
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "k")
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: client)
    img = tmp_path / "p.jpg"
    img.write_bytes(b"\xff\xd8\xff")
    read = ex.openai_recogniser(prompt="bern_1528.md", reasoning="low")
    blank = read(img, "gemini-3.8-flash")
    assert blank.text == "" and blank.finish_reason == "content_filter"
    assert read(img, "gemini-4-argon").finish_reason == "stop"


# ── Claude models, read at Anthropic's own API ───────────────────────────────
#
# A `claude-…` id goes to Anthropic's SDK, every other id to GEMINI_BASE_URL.
# The record must be the same as for a Gemini reading, or the two cannot be
# compared; and a refusal must not be rescued by another model, or the reading
# would carry the wrong model's name.

class _Stream:
    def __init__(self, message):
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self.message


def _claude(monkeypatch, answers, sent=None):
    """A fake Anthropic client answering ``(text, stop_reason, out_tokens)``."""
    from types import SimpleNamespace

    import anthropic
    answers = iter(answers)

    def stream(**body):
        if sent is not None:
            sent.append(body)
        text, stop, n = next(answers)
        blocks = [SimpleNamespace(type="thinking", thinking="")]
        if text:
            blocks.append(SimpleNamespace(type="text", text=text))
        return _Stream(SimpleNamespace(
            content=blocks, stop_reason=stop,
            usage=SimpleNamespace(input_tokens=1500, output_tokens=n)))

    client = SimpleNamespace(messages=SimpleNamespace(stream=stream))
    monkeypatch.setattr(ex.config, "ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: client)


def _page(tmp_path):
    img = tmp_path / "p.jpg"
    img.write_bytes(b"\xff\xd8\xff")
    return img


def test_claude_ids_are_recognised():
    assert ex.is_claude("claude-fable-5-2")
    assert not ex.is_claude("gemini-4-carbon")


def test_without_an_anthropic_key_a_claude_run_refuses_before_any_call(monkeypatch):
    monkeypatch.setattr(ex.config, "ANTHROPIC_API_KEY", "")

    with pytest.raises(RuntimeError) as exc:
        ex.external_recogniser(["claude-fable-5-2"])

    assert "ANTHROPIC_API_KEY" in str(exc.value)
    assert "ps" in str(exc.value)


@pytest.mark.parametrize("level", ["none", "minimal"])
def test_claude_refuses_a_level_it_has_no_counterpart_for(monkeypatch, level):
    """Claude always thinks: "none" would be silently something else."""
    monkeypatch.setattr(ex.config, "ANTHROPIC_API_KEY", "k")

    with pytest.raises(ValueError):
        ex.anthropic_recogniser(reasoning=level)


def test_a_claude_reading_carries_the_same_record(monkeypatch, tmp_path):
    sent = []
    _claude(monkeypatch, [("Item der Thurm", "end_turn", 900)], sent)
    read = ex.external_recogniser(["claude-fable-5-2"], prompt="bern_1528.md",
                                  reasoning="low", max_tokens=8192)

    r = read(_page(tmp_path), "claude-fable-5-2")

    body = sent[0]
    assert body["model"] == "claude-fable-5-2"
    assert body["max_tokens"] == 8192
    assert body["output_config"] == {"effort": "low"}
    image, prompt = body["messages"][0]["content"]
    assert image["type"] == "image" and image["source"]["media_type"] == "image/jpeg"
    assert prompt["type"] == "text" and prompt["text"]
    assert "fallbacks" not in body            # a measurement: no other model
    assert r.text == "Item der Thurm"          # thinking blocks are not text
    assert not r.truncated and r.finish_reason == "end_turn"
    assert (r.prompt_tokens, r.completion_tokens) == (1500, 900)
    assert r.service_version.startswith("claude-fable-5-2@prompt-")
    assert r.service_version.endswith("+think-low")
    assert r.lines == []


def test_a_cut_off_or_refused_claude_page_says_so(monkeypatch, tmp_path):
    _claude(monkeypatch, [("Item der", "max_tokens", 8192), ("", "refusal", 0)])
    read = ex.anthropic_recogniser(reasoning="low", max_tokens=8192)

    cut = read(_page(tmp_path), "claude-fable-5-2")
    refused = read(_page(tmp_path), "claude-fable-5-2")

    assert cut.truncated and cut.finish_reason == "max_tokens"
    assert refused.text == "" and refused.finish_reason == "refusal"
    assert read.spend.calls == 2


def test_both_backends_declare_the_same_settings(monkeypatch):
    """`is_complete` re-opens a cut-off page when the settings change; a Claude
    page must not look changed merely because another backend read it."""
    monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "k")
    monkeypatch.setattr(ex.config, "ANTHROPIC_API_KEY", "k")
    import anthropic
    import openai
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: object())
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: object())

    a = ex.openai_recogniser(reasoning="low", max_tokens=8192).settings
    b = ex.anthropic_recogniser(reasoning="low", max_tokens=8192).settings

    assert a == b == "prompt-092fb6b0+think-low|max8192"


def test_a_run_needs_only_the_key_of_the_models_it_reads(monkeypatch):
    monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "")
    _claude(monkeypatch, [])
    assert ex.external_recogniser(["claude-fable-5-2"]) is not None

    monkeypatch.setattr(ex.config, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "k")
    import openai
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: object())
    assert ex.external_recogniser(["gemini-4-carbon"]) is not None


def test_a_mixed_run_reads_each_model_at_its_own_api(monkeypatch, tmp_path):
    from types import SimpleNamespace

    import openai
    _claude(monkeypatch, [("claude text", "end_turn", 5)])

    def create(**body):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="gemini text"),
                                     finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=3))
    monkeypatch.setattr(ex.config, "GEMINI_API_KEY", "k")
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    read = ex.external_recogniser(["gemini-4-carbon", "claude-fable-5-2"],
                                  prompt="bern_1528.md", reasoning="low")

    assert read(_page(tmp_path), "gemini-4-carbon").text == "gemini text"
    assert read(_page(tmp_path), "claude-fable-5-2").text == "claude text"
    assert read.spend.calls == 2              # one tally for the whole run


def test_a_claude_preflight_asks_anthropic(monkeypatch):
    from types import SimpleNamespace

    import anthropic

    class Missing(Exception):
        pass

    def retrieve(model):
        if model != "claude-fable-5-2":
            raise Missing(model)
        return SimpleNamespace(id=model)
    monkeypatch.setattr(anthropic, "NotFoundError", Missing)
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: SimpleNamespace(
        models=SimpleNamespace(retrieve=retrieve)))
    monkeypatch.setattr(ex.config, "ANTHROPIC_API_KEY", "k")

    ok = ex.preflight("claude-fable-5-2")
    typo = ex.preflight("claude-fabel-5-2")

    assert ok.listed and "api.anthropic.com" in ok.line
    assert typo.refused and "api.anthropic.com" in typo.line


def test_a_claude_preflight_without_a_key_is_a_refusal(monkeypatch):
    monkeypatch.setattr(ex.config, "ANTHROPIC_API_KEY", "")

    assert ex.preflight("claude-fable-5-2").refused
