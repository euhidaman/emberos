"""Bounded HTTP transport for a model process that EmberOS owns."""
from http.client import HTTPConnection, HTTPException
import json
import math
import time

from emberos.model_packs import ModelError
from emberos.policy import parse_json

MAX_RESPONSE_BYTES = 65536


class RuntimeFailure(ModelError):
    """The native server cannot perform inference."""


class ContextLimit(ModelError):
    """The intact request and prompt exceed the input budget."""


def completion_payload(messages, temperature, max_tokens, context_size):
    if (not isinstance(messages, list) or not 1 <= len(messages) <= 64
            or any(not isinstance(m, dict) or set(m) != {"role", "content"}
                   or m["role"] not in ("system", "user", "assistant")
                   or not isinstance(m["content"], str) for m in messages)):
        raise ModelError("Invalid local model input.")
    if (type(max_tokens) is not int or not 1 <= max_tokens < context_size
            or type(temperature) not in (int, float) or not 0 <= temperature <= 2
            or not math.isfinite(temperature)):
        raise ModelError("Invalid local model generation limits.")
    # Bound the serialized input before it reaches the runtime. The runtime
    # enforces its native token context, including the actual chat template.
    try:
        text_bytes = sum(len(m["content"].encode("utf-8")) for m in messages)
    except UnicodeError as exc:
        raise ModelError("Invalid local model text.") from exc
    if text_bytes + 64 * len(messages) > 4 * (context_size - max_tokens):
        raise ContextLimit("The request exceeds the local model input limit.")
    return {"messages": messages, "temperature": temperature,
            "max_tokens": max_tokens, "stream": False}


def completion_text(body, measurement=None):
    if len(body) > MAX_RESPONSE_BYTES:
        raise ModelError("The local model response exceeds its size limit.")
    try:
        data = parse_json(body)
        choices = data["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError("Invalid choices")
        choice = choices[0]
        message = choice["message"]
        text = message["content"]
        if (choice["finish_reason"] != "stop" or message.get("role") != "assistant"
                or not isinstance(text, str) or not text.strip()
                or len(text.encode("utf-8")) > MAX_RESPONSE_BYTES):
            raise ValueError("Incomplete or invalid response")
        # Native tool-call structures must never bypass the proposal parser.
        if message.get("tool_calls") or message.get("function_call"):
            raise ValueError("Unexpected native tool call")
        if measurement is not None:
            usage = data.get("usage")
            tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
            if type(tokens) is int and tokens >= 0:
                # Use the native response count. Byte budgets are not tokens.
                measurement["reported_prompt_tokens"].append(tokens)
        return text
    except (TypeError, KeyError, ValueError, AttributeError, RecursionError) as exc:
        raise ModelError("Invalid or incomplete local model response.") from exc


def owned_request(process, port, method, path, *, deadline, token=None, payload=None):
    """Prove that the connected TCP socket belongs to the owned process.

    A health response alone cannot identify the native server. Check the
    accepted connection before transmitting the key or any request data.
    """
    connection = HTTPConnection("127.0.0.1", port,
                                timeout=max(0.01, deadline - time.monotonic()))
    try:
        connection.connect()
        local = connection.sock.getsockname()
        remote = connection.sock.getpeername()
        while time.monotonic() < deadline:
            if not process.is_running():
                raise RuntimeFailure("The local model process exited.")
            if process.owns_connection(local, remote):
                break
            time.sleep(0.02)
        else:
            raise RuntimeFailure("Cannot verify the local model listener identity.")

        connection.sock.settimeout(max(0.01, deadline - time.monotonic()))
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "Connection": "close"}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        body = None if payload is None else json.dumps(payload, ensure_ascii=False,
                                                       allow_nan=False).encode("utf-8")
        connection.request(method, path, body, headers)
        # A response with Connection: close owns its socket independently.
        with connection.getresponse() as response:
            if response.status not in (200, 401, 403, 503):
                raise RuntimeFailure("The local runtime rejected the request.")
            content = response.read(MAX_RESPONSE_BYTES + 1)
            if len(content) > MAX_RESPONSE_BYTES:
                raise ModelError("The local model response exceeds its size limit.")
            return response.status, content
    except (OSError, HTTPException) as exc:
        raise RuntimeFailure("The local model connection failed.") from exc
    finally:
        connection.close()
