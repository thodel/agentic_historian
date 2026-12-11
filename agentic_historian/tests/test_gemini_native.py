"""Tests for gemini_native: the native Gemini 4 route with cache writes off (vendored from iuris-atr)."""
import json

import httpx
import openai
import pytest
from agentic_historian import gemini_native as G

SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}


def client(handler, max_retries=0):
    oa = openai.OpenAI(base_url="https://generativelanguage.googleapis.com/v1beta/openai/", api_key="k",
                       max_retries=max_retries)
    c = G.NativeGemini(oa)
    c.http = httpx.Client(transport=httpx.MockTransport(handler))
    return c


def call(c, model="gemini-4-carbon", **kw):
    return c.chat.completions.create(model=model, messages=[
        {"role": "system", "content": "sys"},
        {"role": "user", "content": [{"type": "text", "text": "read"},
                                     {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}]}],
        max_tokens=100, reasoning_effort="low",
        response_format={"type": "json_schema", "json_schema": {"name": "p", "strict": True, "schema": SCHEMA}}, **kw)


OK = {"candidates": [{"content": {"parts": [{"text": "thinking…", "thought": True}, {"text": '{"a":'}, {"text": '"x"}'}]},
                      "finishReason": "MAX_TOKENS"}],
      "usageMetadata": {"promptTokenCount": 5000, "candidatesTokenCount": 30, "thoughtsTokenCount": 70,
                        "totalTokenCount": 5100, "cachedContentTokenCount": 4096},
      "modelVersion": "gemini-4-carbon-001"}


def test_request_is_native_with_cache_writes_off():
    seen = {}

    def h(req):
        seen["url"], seen["body"], seen["key"] = str(req.url), json.loads(req.content), req.headers["x-goog-api-key"]
        return httpx.Response(200, json=OK)

    call(client(h))
    b = seen["body"]
    assert seen["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-carbon:generateContent"
    assert seen["key"] == "k"
    assert b["cacheControl"] == {"mode": "OFF"}
    assert b["systemInstruction"] == {"parts": [{"text": "sys"}]}
    assert b["contents"] == [{"role": "user", "parts": [{"text": "read"},
                                                        {"inlineData": {"mimeType": "image/jpeg", "data": "QUJD"}}]}]
    gc = b["generationConfig"]
    assert gc["maxOutputTokens"] == 100 and gc["thinkingConfig"] == {"thinkingLevel": "low"}
    assert gc["responseMimeType"] == "application/json" and gc["responseJsonSchema"] == SCHEMA


def test_cache_on_leaves_the_field_out():
    assert "cacheControl" not in G.request_body([{"role": "user", "content": "x"}], cache="on")


def test_answer_looks_like_openai():
    a = call(client(lambda req: httpx.Response(200, json=OK)))
    c = a.choices[0]
    assert c.message.content == '{"a":"x"}'                   # thought parts are not the answer
    assert c.finish_reason == "length"
    assert a.model == "gemini-4-carbon-001"
    assert (a.usage.prompt_tokens, a.usage.completion_tokens, a.usage.total_tokens) == (5000, 100, 5100)
    assert a.usage.cached_tokens == 4096


def test_blocked_prompt_gives_empty_answer():
    a = call(client(lambda req: httpx.Response(200, json={"promptFeedback": {"blockReason": "OTHER"}})))
    assert a.choices[0].message.content == "" and a.choices[0].finish_reason == "blocked:OTHER"


@pytest.mark.parametrize("code,cls", [(400, openai.BadRequestError), (401, openai.AuthenticationError),
                                      (403, openai.PermissionDeniedError), (404, openai.NotFoundError),
                                      (429, openai.RateLimitError), (503, openai.InternalServerError)])
def test_errors_are_openai_exceptions(code, cls):
    with pytest.raises(cls) as e:
        call(client(lambda req: httpx.Response(code, json={"error": {"code": code, "message": "spending cap"}})))
    assert e.value.status_code == code and "spending cap" in str(e.value)
    assert isinstance(e.value, openai.APIStatusError)


def test_retries_outages_but_not_refusals():
    n = {"503": 0, "400": 0}

    def flaky(req):
        n["503"] += 1
        return httpx.Response(503, json={}) if n["503"] < 3 else httpx.Response(200, json=OK)

    assert call(client(flaky, max_retries=2)).choices[0].message.content
    assert n["503"] == 3

    def refuse(req):
        n["400"] += 1
        return httpx.Response(400, json={"error": {"message": "bad"}})

    with pytest.raises(openai.BadRequestError):
        call(client(refuse, max_retries=2))
    assert n["400"] == 1


def test_connection_error_is_openai_connection_error():
    def down(req):
        raise httpx.ConnectError("refused", request=req)

    with pytest.raises(openai.APIConnectionError):
        call(client(down))


def test_gemini_3_stays_on_the_openai_endpoint():
    class Fake:
        api_key, timeout, max_retries = "k", 10, 0
        base_url = "https://generativelanguage.googleapis.com/v1beta/openai/"

        class chat:
            class completions:
                @staticmethod
                def create(**kw):
                    return "openai:" + kw["model"]

    c = G.NativeGemini(Fake())
    c.http = httpx.Client(transport=httpx.MockTransport(lambda req: pytest.fail("went native")))
    assert c.chat.completions.create(model="gemini-3.8-flash", messages=[]) == "openai:gemini-3.8-flash"
    assert G.native_model("gemini-4-argon") and G.native_model("models/gemini-4-hydrogen")
    assert not G.native_model("gemini-3.8-flash") and not G.native_model("qwen3.8-27b")


def test_untranslated_arguments_are_refused():
    with pytest.raises(TypeError):
        call(client(lambda req: httpx.Response(200, json=OK)), tools=[{"type": "function"}])


def test_other_hosts_keep_the_openai_route(monkeypatch):
    monkeypatch.delenv("GEMINI_NATIVE", raising=False)

    class Fake:
        base_url = "http://127.0.0.1:8979/"

        class chat:
            class completions:
                @staticmethod
                def create(**kw):
                    return "openai"

    assert G.NativeGemini(Fake()).chat.completions.create(model="gemini-4-carbon", messages=[]) == "openai"
    monkeypatch.setenv("GEMINI_NATIVE", "1")
    assert G.NativeGemini(Fake()).enabled


def test_remote_image_urls_keep_the_openai_route():
    class Fake:
        api_key, timeout, max_retries = "k", 10, 0
        base_url = "https://generativelanguage.googleapis.com/v1beta/openai/"

        class chat:
            class completions:
                @staticmethod
                def create(**kw):
                    return "openai"

    c = G.NativeGemini(Fake())
    msg = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://x/a.jpg"}}]}]
    assert c.chat.completions.create(model="gemini-4-argon", messages=msg) == "openai"
