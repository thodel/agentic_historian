"""Gemini 4 over the native generateContent API, behind the OpenAI client's chat.completions.create.

Why: from 12.01.2027 Google bills cache writes on Gemini 4 at 1.25x the input price. Our requests
(short fixed prompt + a unique page image) never reuse a cache, so every write is pure surcharge.
The opt-out (cacheControl.mode = OFF) exists only on the native API; the OpenAI-compatible endpoint
rejects the field (tested 11.12.2026). Gemini 3.x and older are not affected and stay on that endpoint.

    client = NativeGemini(OpenAI(base_url=..., api_key=...))   # drop-in for the OpenAI client
    client.chat.completions.create(model="gemini-4-carbon", messages=[...], ...)

Only what our callers use is translated: text and data-URL image parts, a system message,
max_tokens, reasoning_effort, response_format json_schema. The answer looks like the OpenAI one
(choices[0].message.content, finish_reason, model, usage.prompt_tokens/completion_tokens/total_tokens),
with usage.cached_tokens added. Errors are the openai exceptions the OpenAI client raises (BadRequestError, RateLimitError, ...).
Canonical copy: iuris-atr/gemini_native.py in claude-workspace; vendored elsewhere, keep in step.
"""
import os
import re
import time
from types import SimpleNamespace

import httpx

FINISH = {"STOP": "stop", "MAX_TOKENS": "length", "SAFETY": "content_filter", "RECITATION": "content_filter"}
#: GEMINI_CACHE=on writes caches again (worth it only for a fixed prefix >= 4,096 tokens sent every few minutes)
CACHE = os.environ.get("GEMINI_CACHE", "off").lower()


def native_model(model):
    return bool(re.match(r"(models/)?gemini-([4-9]|\d\d)", model or ""))


def status_error(r, message):
    """The openai exception the OpenAI client would raise for this response, so callers keep their except clauses."""
    import openai
    cls = {400: openai.BadRequestError, 401: openai.AuthenticationError, 403: openai.PermissionDeniedError,
           404: openai.NotFoundError, 409: openai.ConflictError, 422: openai.UnprocessableEntityError,
           429: openai.RateLimitError}.get(r.status_code)
    if cls is None:
        cls = openai.InternalServerError if r.status_code >= 500 else openai.APIStatusError
    try:
        body = r.json()
    except ValueError:
        body = None
    return cls(message, response=r, body=body)


def _remote_images(messages):
    """An image given by http(s) URL: the native API cannot fetch it inline, so such a request keeps the OpenAI route."""
    return any(p.get("type") == "image_url" and not p["image_url"]["url"].startswith("data:")
               for m in messages if not isinstance(m["content"], str) for p in m["content"])


def _parts(content):
    if isinstance(content, str):
        return [{"text": content}]
    out = []
    for p in content:
        if p["type"] == "text":
            out.append({"text": p["text"]})
        elif p["type"] == "image_url":
            m = re.match(r"data:([^;]+);base64,(.*)", p["image_url"]["url"], re.DOTALL)
            if not m:
                raise ValueError("only data: URLs are supported for images")
            out.append({"inlineData": {"mimeType": m[1], "data": m[2]}})
        else:
            raise ValueError(f"unsupported content part {p['type']}")
    return out


def request_body(messages, max_tokens=None, reasoning_effort=None, response_format=None, temperature=None,
                 cache=CACHE):
    body, contents, system = {}, [], []
    for m in messages:
        if m["role"] == "system":
            system += _parts(m["content"])
        else:
            contents.append({"role": "model" if m["role"] == "assistant" else "user", "parts": _parts(m["content"])})
    body["contents"] = contents
    if system:
        body["systemInstruction"] = {"parts": system}
    gc = {}
    if max_tokens:
        gc["maxOutputTokens"] = max_tokens
    if temperature is not None:
        gc["temperature"] = temperature
    if reasoning_effort:
        gc["thinkingConfig"] = {"thinkingLevel": reasoning_effort}
    if response_format and response_format.get("type") == "json_schema":
        gc["responseMimeType"] = "application/json"
        gc["responseJsonSchema"] = response_format["json_schema"]["schema"]
    elif response_format and response_format.get("type") == "json_object":
        gc["responseMimeType"] = "application/json"
    if gc:
        body["generationConfig"] = gc
    if cache != "on":
        body["cacheControl"] = {"mode": "OFF"}
    return body


def answer(j, model):
    u = j.get("usageMetadata") or {}
    cands = j.get("candidates") or []
    if cands:
        c = cands[0]
        text = "".join(p.get("text", "") for p in (c.get("content") or {}).get("parts", []) if not p.get("thought"))
        reason = c.get("finishReason") or ""
        finish = FINISH.get(reason, reason.lower() or None)
    else:                                                      # the prompt itself was blocked
        text, finish = "", "blocked:" + str((j.get("promptFeedback") or {}).get("blockReason"))
    out = (u.get("candidatesTokenCount") or 0) + (u.get("thoughtsTokenCount") or 0)
    usage = SimpleNamespace(prompt_tokens=u.get("promptTokenCount") or 0, completion_tokens=out,
                            total_tokens=u.get("totalTokenCount") or 0, cached_tokens=u.get("cachedContentTokenCount") or 0,
                            thoughts_tokens=u.get("thoughtsTokenCount") or 0)
    msg = SimpleNamespace(content=text, role="assistant")
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish, index=0)],
                           model=j.get("modelVersion") or model, usage=usage)


class _Completions:
    def __init__(self, outer):
        self.o = outer

    def create(self, model, messages, **kw):
        if not (self.o.enabled and native_model(model)) or _remote_images(messages):
            return self.o.openai.chat.completions.create(model=model, messages=messages, **kw)
        kw.pop("extra_body", None)
        body = request_body(messages, kw.pop("max_tokens", None) or kw.pop("max_completion_tokens", None),
                            kw.pop("reasoning_effort", None), kw.pop("response_format", None), kw.pop("temperature", None))
        if kw:
            raise TypeError(f"NativeGemini does not translate {sorted(kw)}")
        name = model.split("/")[-1]
        for attempt in range(self.o.max_retries + 1):
            try:
                r = self.o.http.post(f"{self.o.root}{name}:generateContent", json=body, headers={"x-goog-api-key": self.o.key})
            except httpx.TimeoutException as e:
                import openai
                err = openai.APITimeoutError(request=e.request)
            except httpx.HTTPError as e:
                import openai
                err = openai.APIConnectionError(message=f"{type(e).__name__}: {e}", request=e.request)
            else:
                if r.status_code == 200:
                    return answer(r.json(), name)
                try:
                    msg = r.json().get("error", {}).get("message", r.text)
                except ValueError:
                    msg = r.text
                err = status_error(r, f"Error code: {r.status_code} - {msg[:600]}")
                if r.status_code not in (408, 429) and r.status_code < 500:
                    raise err
            if attempt < self.o.max_retries:
                time.sleep(min(2 ** attempt * 2, 20))
        raise err


class NativeGemini:
    """Wraps an OpenAI client pointed at Google's OpenAI-compatible endpoint; Gemini 4 goes native."""

    def __init__(self, openai_client, timeout=None, max_retries=None):
        self.openai = openai_client
        self.key = getattr(openai_client, "api_key", None)
        base = str(getattr(openai_client, "base_url", "") or "").rstrip("/")   # …/v1beta/openai -> …/v1beta/models/
        # native only towards Google itself (or a test double that asks for it); anything else keeps the OpenAI route
        self.enabled = "generativelanguage.googleapis.com" in base or os.environ.get("GEMINI_NATIVE") == "1"
        self.root = (base.removesuffix("/openai")) + "/models/"
        t = timeout if timeout is not None else getattr(openai_client, "timeout", 300)
        self.http = httpx.Client(timeout=t if isinstance(t, (int, float, httpx.Timeout)) else 300)
        self.max_retries = getattr(openai_client, "max_retries", 2) if max_retries is None else max_retries
        self.chat = SimpleNamespace(completions=_Completions(self))
