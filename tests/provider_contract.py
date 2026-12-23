"""Acceptance checks for Member 1A's Gemini and Groq adapters.

To run them against real adapters, set
``CHANGEGUARD_PROVIDER_ADAPTERS=module:factory`` where

    factory(provider, model_id, api_key, transport, timeout_seconds) -> ModelCall

``provider`` is "gemini" or "groq". The adapter must send every request through
``transport`` (an ``httpx.BaseTransport``), take the key only from ``api_key``,
and report every failure as ``ModelError(kind)``. No request leaves the machine.

``stub_factory`` is a test double, not a provider adapter: it only talks to
``.invalid`` hosts. Passing with it shows the checks run, nothing more.

Response shapes: Groq's field names follow its API reference (read 2026-12-23).
Gemini's text and usage fields follow the generateContent reference; its key
header follows ``backend/agents.py``; ``maxOutputTokens`` was not confirmed there.
"""

import importlib
import json
import logging
import os
import threading
import time
import traceback

import httpx
import pytest

from backend.ai import contracts as c
from backend.ai import risk_agent as ra
from backend.ai.workflow import FALLBACK_KINDS

ENV = "CHANGEGUARD_PROVIDER_ADAPTERS"
PROVIDERS = ("gemini", "groq")
MODEL = "test-model"
KEY = "KEYMARKER-do-not-print-7f3a"
CAP = 777
Kind = c.ErrorKind


class Gemini:
    @staticmethod
    def body(text, tokens_in=11, tokens_out=7, thoughts=None):
        usage = {"promptTokenCount": tokens_in, "candidatesTokenCount": tokens_out}
        if thoughts is not None:
            usage["thoughtsTokenCount"] = thoughts
        content = {"parts": [{"text": text}]}
        return {
            "candidates": [{"content": content, "finishReason": "STOP"}],
            "usageMetadata": usage,
        }

    usage_key = "usageMetadata"
    unusable = (
        {},
        {"candidates": []},
        {"candidates": [{"finishReason": "SAFETY"}]},
        {"candidates": [{"content": {"parts": [{"text": ""}]}}]},
    )

    @staticmethod
    def cap(sent):
        return sent.get("generationConfig", {}).get("maxOutputTokens")

    @staticmethod
    def prompt(sent):
        return sent["contents"][-1]["parts"][-1]["text"]

    @staticmethod
    def request(prompt, cap):
        return {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": cap},
        }

    @staticmethod
    def read(data):
        candidate = data["candidates"][0]
        usage = data.get("usageMetadata", {})
        out = usage.get("candidatesTokenCount")
        if out is not None:
            out += usage.get("thoughtsTokenCount", 0)
        text = candidate["content"]["parts"][0]["text"]
        return text, usage.get("promptTokenCount"), out

    @staticmethod
    def key_header(key):
        return "x-goog-api-key", key


class Groq:
    @staticmethod
    def body(text, tokens_in=11, tokens_out=7):
        message = {"role": "assistant", "content": text}
        return {
            "choices": [{"message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": tokens_in, "completion_tokens": tokens_out},
        }

    usage_key = "usage"
    unusable = (
        {},
        {"choices": []},
        {"choices": [{"message": {"content": None}}]},
        {"choices": [{"message": {"content": ""}}]},
    )

    @staticmethod
    def cap(sent):
        return sent.get("max_completion_tokens")

    @staticmethod
    def prompt(sent):
        return sent["messages"][-1]["content"]

    @staticmethod
    def request(prompt, cap):
        messages = [{"role": "user", "content": prompt}]
        return {"messages": messages, "max_completion_tokens": cap}

    @staticmethod
    def read(data):
        usage = data.get("usage", {})
        return (
            data["choices"][0]["message"]["content"],
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
        )

    @staticmethod
    def key_header(key):
        return "authorization", f"Bearer {key}"


DIALECTS = {"gemini": Gemini, "groq": Groq}


class Wire(httpx.BaseTransport):
    """The fake network. It records every request and how many overlap."""

    def __init__(self, respond):
        self.respond, self.requests = respond, []
        self.active = self.peak = 0
        self.lock = threading.Lock()

    def handle_request(self, request):
        with self.lock:
            self.requests.append(request)
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            request.read()
            return self.respond(request)
        finally:
            with self.lock:
                self.active -= 1


def answering(status=200, body=None, headers=None, raw=None):
    def respond(request):
        if raw is not None:
            return httpx.Response(status, content=raw, headers=headers)
        return httpx.Response(status, json=body or {}, headers=headers)

    return respond


def raising(error):
    def respond(request):
        raise error

    return respond


# --- Stub -------------------------------------------------------------------

STATUS_KINDS = {
    401: Kind.AUTH,
    403: Kind.AUTH,
    408: Kind.TIMEOUT,
    413: Kind.CONTEXT_TOO_LARGE,
    429: Kind.RATE_LIMITED,
    500: Kind.PROVIDER_UNAVAILABLE,
    502: Kind.PROVIDER_UNAVAILABLE,
    503: Kind.PROVIDER_UNAVAILABLE,
    504: Kind.TIMEOUT,  # a deadline, not a confirmed outage
}


def stub_factory(provider, model_id, api_key, transport, timeout_seconds, flaw=None):
    """A test double. ``flaw`` breaks one rule, to prove the checks notice."""
    dialect = DIALECTS[provider]

    def once(prompt, cap):
        name, value = dialect.key_header(api_key)
        url = f"https://{provider}.invalid/{model_id}"
        if flaw == "key_in_url":
            url += f"?key={api_key}"
        deadline = time.monotonic() + timeout_seconds
        with httpx.Client(
            transport=transport,
            timeout=timeout_seconds,
            trust_env=False,
            follow_redirects=flaw == "redirects",
        ) as client:
            body = dialect.request(prompt, 4096 if flaw == "no_cap" else cap)
            with client.stream(
                "POST", url, json=body, headers={name: value}
            ) as response:
                received = b""
                for chunk in response.iter_bytes():
                    received += chunk
                    if flaw != "no_deadline" and time.monotonic() > deadline:
                        raise ra.ModelError(Kind.TIMEOUT)
        return response.status_code, received

    def call(prompt, cap):
        try:
            status, received = once(prompt, cap)
            if flaw == "retries" and status >= 429:
                status, received = once(prompt, cap)
        except httpx.TimeoutException:
            if flaw == "raw_timeout":
                raise
            raise ra.ModelError(Kind.TIMEOUT) from None
        except httpx.ConnectError:
            raise ra.ModelError(Kind.PROVIDER_UNAVAILABLE) from None
        except httpx.HTTPError:
            raise ra.ModelError(Kind.INTERNAL) from None
        if status != 200:
            raise ra.ModelError(STATUS_KINDS.get(status, Kind.BAD_REQUEST))
        try:
            text, tokens_in, tokens_out = dialect.read(json.loads(received))
            if not text:
                raise ValueError("empty")
        except (ValueError, LookupError, TypeError, AttributeError):
            raise ra.ModelError(Kind.MALFORMED_RESPONSE) from None
        return ra.ModelReply(
            text=text, input_tokens=tokens_in, output_tokens=tokens_out
        )

    return call


def load(kind):
    if kind == "stub":
        return stub_factory
    spec = os.environ.get(ENV)
    if not spec:
        pytest.skip(f"Member 1A's adapters not supplied ({ENV}); NOT verified")
    module, _, name = spec.partition(":")
    return getattr(importlib.import_module(module), name)


# --- Checks, each usable against any factory --------------------------------


def adapter(factory, provider, wire, timeout=5.0):
    return factory(provider, MODEL, KEY, wire, timeout)


def outcome(call, prompt="CODE hello", cap=CAP):
    """(reply, kind, everything a failure would print)."""
    try:
        return call(prompt, cap), None, ""
    except ra.ModelError as exc:
        return None, exc.kind, "".join(traceback.format_exception(exc)) + repr(exc)
    except Exception as exc:  # the workflow would class this as internal
        return None, f"<{type(exc).__name__}>", "".join(traceback.format_exception(exc))


def fails_as(factory, provider, respond, expected, timeout=5.0):
    wire = Wire(respond)
    reply, kind, printed = outcome(adapter(factory, provider, wire, timeout))
    assert reply is None and kind == expected, f"got {kind}, wanted {expected}"
    assert len(wire.requests) == 1, f"{len(wire.requests)} requests for one call"
    assert KEY not in printed


def success(factory, provider):
    dialect = DIALECTS[provider]
    wire = Wire(answering(body=dialect.body('{"ok": 1}', 11, 7)))
    reply, kind, _ = outcome(adapter(factory, provider, wire, timeout=5.0))
    assert kind is None and reply.text == '{"ok": 1}'
    assert (reply.input_tokens, reply.output_tokens) == (11, 7)
    (request,) = wire.requests
    sent = json.loads(request.content)
    assert dialect.prompt(sent) == "CODE hello"
    assert dialect.cap(sent) == CAP, "the output limit was not passed on"
    limits = request.extensions.get("timeout", {})
    assert limits and all(v is not None and v <= 5.0 for v in limits.values())
    name, value = dialect.key_header(KEY)
    assert request.headers.get(name) == value
    assert KEY not in str(request.url) and KEY not in request.content.decode()


def usage_missing(factory, provider):
    dialect = DIALECTS[provider]
    body = dialect.body("x")
    del body[dialect.usage_key]
    wire = Wire(answering(body=body))
    reply, kind, _ = outcome(adapter(factory, provider, wire))
    assert kind is None
    assert (reply.input_tokens, reply.output_tokens) == (None, None)


def thinking_tokens_counted(factory, provider):
    if provider != "gemini":
        return
    wire = Wire(answering(body=Gemini.body("x", 11, 7, thoughts=30)))
    reply, _, _ = outcome(adapter(factory, provider, wire))
    assert reply.output_tokens == 37


def statuses(factory, provider):
    echo = {"error": {"message": f"bad key {KEY}"}}
    for status, expected in {
        **STATUS_KINDS,
        400: Kind.BAD_REQUEST,
        404: Kind.BAD_REQUEST,
        422: Kind.BAD_REQUEST,
    }.items():
        fails_as(factory, provider, answering(status, echo), expected)


def redirects_not_followed(factory, provider):
    moved = answering(302, headers={"location": "https://elsewhere.invalid/"})
    fails_as(factory, provider, moved, Kind.BAD_REQUEST)


def timeouts(factory, provider):
    for error in (
        httpx.ReadTimeout,
        httpx.WriteTimeout,
        httpx.ConnectTimeout,
        httpx.PoolTimeout,
    ):
        fails_as(factory, provider, raising(error(KEY)), Kind.TIMEOUT)


def refused_connection(factory, provider):
    respond = raising(httpx.ConnectError(KEY))
    fails_as(factory, provider, respond, Kind.PROVIDER_UNAVAILABLE)


def ambiguous_failures_never_allow_fallback(factory, provider):
    for error in (httpx.ReadError, httpx.RemoteProtocolError, RuntimeError):
        wire = Wire(raising(error(f"failed with {KEY}")))
        reply, kind, _ = outcome(adapter(factory, provider, wire))
        assert reply is None and kind not in FALLBACK_KINDS
        assert len(wire.requests) == 1


class Trickle(httpx.SyncByteStream):
    """A response that never stalls long enough to trip a per-read timeout."""

    def __iter__(self):
        for _ in range(60):
            time.sleep(0.05)
            yield b" "


def total_deadline(factory, provider):
    wire = Wire(lambda request: httpx.Response(200, stream=Trickle()))
    call = adapter(factory, provider, wire, timeout=0.3)
    started = time.monotonic()
    _, kind, _ = outcome(call)
    assert kind == Kind.TIMEOUT and time.monotonic() - started < 2.0


def unusable_replies(factory, provider):
    for body in DIALECTS[provider].unusable:
        fails_as(factory, provider, answering(body=body), Kind.MALFORMED_RESPONSE)
    fails_as(factory, provider, answering(raw=b"<html>"), Kind.MALFORMED_RESPONSE)


def key_never_logged(factory, provider):
    records = []
    handler = logging.Handler(level=1)
    handler.emit = lambda record: records.append(record.getMessage())
    root, before = logging.getLogger(), logging.getLogger().level
    root.addHandler(handler)
    root.setLevel(1)
    try:
        for respond in (
            answering(body=DIALECTS[provider].body("x")),
            answering(401, {"error": {"message": KEY}}),
            raising(httpx.ReadTimeout(KEY)),
        ):
            outcome(adapter(factory, provider, Wire(respond)))
    finally:
        root.removeHandler(handler)
        root.setLevel(before)
    assert records and not any(KEY in line for line in records)


CHECKS = (
    success,
    usage_missing,
    thinking_tokens_counted,
    statuses,
    redirects_not_followed,
    timeouts,
    refused_connection,
    ambiguous_failures_never_allow_fallback,
    total_deadline,
    unusable_replies,
    key_never_logged,
)
