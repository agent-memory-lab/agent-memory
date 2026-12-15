"""Opt-in buffered chat on a host-supplied transport. No ambient I/O or credentials.

Ordinary extraction only. This is not a substitute for the sealed-input governor
or a way to attest local weights. The host authorizes transport and expenditure.
"""

import asyncio
import inspect
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic_ns
from typing import Protocol, TypeVar
from urllib.parse import urlsplit

from .retrieval.model_contracts import ModelError, ModelResponse, canonical, count, text
from .retrieval.packing import token_estimate

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    native_schema: bool
    allow_validated_text: bool = False

    def __post_init__(self):
        if type(self.native_schema) is not bool or type(self.allow_validated_text) is not bool:
            raise ModelError("invalid_model_capabilities")
        if not self.native_schema and not self.allow_validated_text:
            raise ModelError("structured_output_required")


@dataclass(frozen=True, slots=True)
class ModelProfile:
    provider: str
    base_url: str
    model: str
    capabilities: ModelCapabilities
    context_tokens: int
    output_tokens: int
    tokenizer_revision: str
    template_revision: str
    max_input_bytes: int = 65536
    max_output_bytes: int = 32768
    timeout_seconds: int = 30

    def __post_init__(self):
        for value in (self.model, self.tokenizer_revision, self.template_revision):
            text(value)
        if type(self.capabilities) is not ModelCapabilities:
            raise ModelError("invalid_model_capabilities")
        if self.provider not in ("ollama", "openai-compatible"):
            raise ModelError("unsupported_model_provider")
        try:
            url = urlsplit(text(self.base_url))
            port = url.port
        except ValueError:
            raise ModelError("invalid_model_endpoint") from None
        path = "/v1" if self.provider == "openai-compatible" else ""
        if (url.path not in (path, path + "/") or not url.hostname
                or url.username is not None or url.password is not None
                or port == 0 or any(c in self.base_url for c in "?#\\")
                or any(c.isspace() or not c.isprintable() for c in self.base_url)
                or not (url.scheme == "https" or (url.scheme == "http"
                        and url.hostname in ("localhost", "127.0.0.1", "::1")))):
            raise ModelError("invalid_model_endpoint")
        if (not 1 <= count(self.output_tokens) < count(self.context_tokens) <= 1048576
                or not 1 <= count(self.max_input_bytes) <= 1048576
                or not 1 <= count(self.max_output_bytes) <= 1048576
                or not 1 <= count(self.timeout_seconds) <= 600):
            raise ModelError("invalid_model_limit")


@dataclass(frozen=True, slots=True)
class ChatReceipt:
    profile: ModelProfile
    observed_at: datetime
    observed_model: str | None
    output_mode: str
    token_count_mode: str
    counted_input: int | None
    reported_input: int | None
    reported_output: int | None
    dispatched: bool
    error: str | None
    latency_ns: int
    retries: int = 0
    actual_microunits: int | None = None


class ChatModelPort(Protocol):
    @property
    def profile(self) -> ModelProfile: ...

    async def complete(self, system: str, user: str, schema: dict, decode: Callable[[dict], T]) -> T:
        """Return only a validated structured result."""
        ...


class BufferedTransport(Protocol):
    async def __call__(self, url: str, body: bytes, *, timeout_seconds: int,
                       max_response_bytes: int) -> bytes:
        """Host sends exactly once, without redirects, enforcing the read bound."""
        ...


def _request(profile, system, user, schema):
    if type(system) is not str or type(user) is not str or type(schema) is not dict or not schema:
        raise ModelError("invalid_model_input")
    native = profile.capabilities.native_schema
    if not native:
        system += "\nReturn only JSON matching this schema:\n" + canonical(schema)
    packet = dict(model=profile.model, stream=False, messages=[
        {"role": "system", "content": system}, {"role": "user", "content": user},
    ])
    if profile.provider == "ollama":
        route = "/api/chat"
        packet.update(think=False, truncate=False, shift=False, keep_alive="0", options=dict(
            num_ctx=profile.context_tokens, num_predict=profile.output_tokens, temperature=0,
        ))
        if native:
            packet["format"] = schema
    else:
        route = "/chat/completions"
        packet["max_completion_tokens"] = profile.output_tokens
        if native:
            packet["response_format"] = dict(
                type="json_schema", json_schema=dict(name="result", strict=True, schema=schema),
            )
    return profile.base_url.rstrip("/") + route, canonical(packet)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ModelError("duplicate_json_field")
    return result


def _object(raw):
    obj = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ModelError("invalid_model_json")
    canonical(obj).encode()  # Reject non-finite numbers and unpaired surrogates.
    return obj


def _response(profile, obj):
    if obj.get("error") is not None:
        raise ModelError("model_response_failed")
    if profile.provider == "ollama":
        if obj["model"] != profile.model or obj["done"] is not True or obj["done_reason"] != "stop":
            raise ModelError("model_output_incomplete")
        message = obj["message"]
        usage = obj.get("prompt_eval_count"), obj.get("eval_count")
    else:
        choice, = obj["choices"]
        if choice["finish_reason"] != "stop":
            raise ModelError("model_output_incomplete")
        message = choice["message"]
        tokens = obj.get("usage", {})
        usage = tokens.get("prompt_tokens"), tokens.get("completion_tokens")
    if (message["role"] != "assistant" or message.get("tool_calls")
            or message.get("function_call") or message.get("refusal")):
        raise ModelError("unsupported_model_output")
    return ModelResponse(message["content"], *usage, None)


@dataclass(frozen=True, slots=True)
class BufferedChatModel:
    profile: ModelProfile
    transport: BufferedTransport
    observe: Callable[[ChatReceipt], None]
    count_payload: Callable[[str], int] | None = None
    approve_counter: Callable[[ModelProfile, Callable], bool] | None = None
    allow_estimate: bool = False

    def __post_init__(self):
        callbacks = (self.observe, self.count_payload, self.approve_counter)
        if (type(self.profile) is not ModelProfile or not callable(self.transport)
                or not callable(self.observe) or any(inspect.iscoroutinefunction(c) for c in callbacks)):
            raise ModelError("invalid_chat_binding")
        if type(self.allow_estimate) is not bool:
            raise ModelError("invalid_model_token_mode")
        if self.count_payload is None:
            if not self.allow_estimate or self.approve_counter is not None:
                raise ModelError("exact_token_counter_required")
        elif not callable(self.count_payload) or not callable(self.approve_counter):
            raise ModelError("token_binding_verifier_required")

    async def _send(self, url: str, body: bytes) -> bytes:
        cfg = self.profile
        # The transport can catch cancellation or even call uncancel(). Keep
        # deadline and caller cancellation on the parent, never on that task.
        async with asyncio.timeout(cfg.timeout_seconds) as deadline:
            request = asyncio.ensure_future(self.transport(
                url, body, timeout_seconds=cfg.timeout_seconds,
                max_response_bytes=cfg.max_output_bytes,
            ))
            try:
                raw = await asyncio.shield(request)
            except asyncio.CancelledError:
                request.cancel()
                # Observe late errors without waiting indefinitely for cleanup.
                request.add_done_callback(lambda f: None if f.cancelled() else f.exception())
                await asyncio.sleep(0)
                raise
        # Blocking host code may have prevented the timer callback from running.
        if deadline.expired() or asyncio.get_running_loop().time() >= deadline.when():
            raise TimeoutError
        return raw

    async def complete(self, system: str, user: str, schema: dict, decode: Callable[[dict], T]) -> T:
        started = monotonic_ns()
        cfg = self.profile
        exact = self.count_payload is not None
        observed = counted = response = None
        dispatched = False
        # Only locally selected failure codes may reach the host diagnostic.
        failure = "invalid_model_input"
        try:
            url, packet = _request(cfg, system, user, schema)
            body = packet.encode()
            failure = "model_input_budget_exceeded"
            if len(body) > cfg.max_input_bytes:
                raise ModelError(failure)
            failure = "model_token_binding_unapproved"
            if exact and self.approve_counter(cfg, self.count_payload) is not True:
                raise ModelError(failure)
            tokens = self.count_payload(packet) if exact else token_estimate(packet)
            if exact and self.approve_counter(cfg, self.count_payload) is not True:
                raise ModelError(failure)
            failure = "invalid_model_token_count"
            if not 1 <= count(tokens) <= 1048576:
                raise ModelError(failure)
            counted = tokens
            failure = "model_input_token_budget_exceeded"
            if tokens + cfg.output_tokens > cfg.context_tokens:
                raise ModelError(failure)
            failure = "model_transport_failed"
            dispatched = True
            raw = await self._send(url, body)
            failure = "model_response_budget_exceeded"
            if type(raw) is not bytes or len(raw) > cfg.max_output_bytes:
                raise ModelError(failure)
            failure = "invalid_model_response"
            obj = _object(raw.decode("utf-8"))
            if not re.fullmatch(r"[a-zA-Z0-9_./:+-]{1,256}", obj["model"]):
                raise ModelError(failure)
            observed = obj["model"]
            response = _response(cfg, obj)
            failure = "model_token_receipt_mismatch"
            if (exact and response.input_tokens != counted
                    or (response.input_tokens or 0) + cfg.output_tokens > cfg.context_tokens
                    or (response.output_tokens or 0) > cfg.output_tokens):
                raise ModelError(failure)
            failure = "invalid_structured_output"
            result = decode(_object(response.text))
            failure = None
            return result
        except asyncio.CancelledError:
            failure = "model_cancelled"
            raise
        except TimeoutError:
            failure = "model_timeout"
            raise ModelError(failure) from None
        except Exception:
            raise ModelError(failure) from None
        finally:
            self.observe(ChatReceipt(
                cfg, datetime.now(UTC), observed,
                "native_schema" if cfg.capabilities.native_schema else "validated_text",
                "exact" if exact else "estimated", counted,
                response.input_tokens if response else None,
                response.output_tokens if response else None, dispatched, failure,
                monotonic_ns() - started,
            ))
