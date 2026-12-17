"""Sentry Agent Tracing (OpenTelemetry GenAI semantic conventions) helpers for IncidentLens.

Compatible with both sentry-sdk 2.x (start_transaction / start_span(op=...) / set_data)
and sentry-sdk 3.x (OTel-native start_span(name=..., attributes=...) / set_attribute).
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from typing import Any, Iterator

from dotenv import load_dotenv

try:
    import sentry_sdk
except ImportError:  # pragma: no cover
    sentry_sdk = None  # type: ignore[assignment]

_SENTRY_INITIALIZED = False


def is_sentry_configured() -> bool:
    """Return True if Sentry SDK is initialized with a DSN."""
    return _SENTRY_INITIALIZED


def set_span_attr(span: Any, key: str, value: Any) -> None:
    """Set a span attribute across both sentry-sdk 3.x (set_attribute) and 2.x (set_data)."""
    if span is None or value is None:
        return
    if hasattr(span, "set_attribute"):
        span.set_attribute(key, value)
    elif hasattr(span, "set_data"):
        span.set_data(key, value)


def _open_span(op: str, name: str, root_if_none: bool = False) -> Any:
    """Open a Sentry span/transaction compatible with sentry-sdk 2.x and 3.x."""
    if root_if_none and hasattr(sentry_sdk, "start_transaction"):
        if sentry_sdk.get_current_span() is None:
            return sentry_sdk.start_transaction(op=op, name=name)
    try:
        return sentry_sdk.start_span(op=op, name=name)
    except TypeError:
        return sentry_sdk.start_span(name=name, attributes={"sentry.op": op})


def init_sentry() -> bool:
    """Initialize sentry-sdk (>=2.41.0) with GenAI integrations if SENTRY_DSN is set.

    Safe to call multiple times (idempotent). Returns True if Sentry is active.
    """
    global _SENTRY_INITIALIZED
    if _SENTRY_INITIALIZED:
        return True

    load_dotenv()
    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn or sentry_sdk is None:
        return False

    integrations: list[Any] = []
    try:
        from sentry_sdk.integrations.google_genai import GoogleGenAIIntegration

        integrations.append(GoogleGenAIIntegration(include_prompts=True))
    except Exception:
        try:
            from sentry_sdk.integrations.google_genai import GoogleGenAIIntegration

            integrations.append(GoogleGenAIIntegration())
        except Exception:
            pass

    try:
        from sentry_sdk.integrations.openai import OpenAIIntegration

        integrations.append(OpenAIIntegration(include_prompts=True))
    except Exception:
        try:
            from sentry_sdk.integrations.openai import OpenAIIntegration

            integrations.append(OpenAIIntegration())
        except Exception:
            pass

    base_kwargs: dict[str, Any] = {
        "dsn": dsn,
        "environment": os.getenv("SENTRY_ENVIRONMENT", "development"),
        "traces_sample_rate": 1.0,
        "integrations": integrations,
    }

    # sentry-sdk 3.x uses data_collection (send_default_pii was removed); 2.x uses send_default_pii
    try:
        sentry_sdk.init(
            **base_kwargs,
            data_collection={"gen_ai": {"inputs": True, "outputs": True}},
        )
    except TypeError:
        try:
            sentry_sdk.init(**base_kwargs, send_default_pii=True)
        except TypeError:
            sentry_sdk.init(**base_kwargs)

    _SENTRY_INITIALIZED = True
    return True


def flush_sentry(timeout: int = 10) -> None:
    """Flush pending Sentry events and spans."""
    if sentry_sdk is not None and _SENTRY_INITIALIZED:
        sentry_sdk.flush(timeout=timeout)


def get_current_trace_id() -> str | None:
    """Return the active Sentry trace ID if a span/transaction is active."""
    if sentry_sdk is None:
        return None
    span = sentry_sdk.get_current_span()
    if span is not None and getattr(span, "trace_id", None):
        return str(span.trace_id)
    return None


def set_token_usage(
    span: Any,
    input_tokens: int | None,
    output_tokens: int | None,
) -> None:
    """Attach OTel GenAI token usage attributes to a Sentry span."""
    if span is None:
        return
    in_tok = int(input_tokens or 0)
    out_tok = int(output_tokens or 0)
    set_span_attr(span, "gen_ai.usage.input_tokens", in_tok)
    set_span_attr(span, "gen_ai.usage.output_tokens", out_tok)
    set_span_attr(span, "gen_ai.usage.total_tokens", in_tok + out_tok)


@contextmanager
def start_agent_span(
    agent_name: str,
    conversation_id: str,
    **extra_data: Any,
) -> Iterator[Any]:
    """Start a gen_ai.invoke_agent span (or root transaction on 2.x if none is active).

    Also binds conversation_id via sentry_sdk.set_conversation_id when available.
    """
    if sentry_sdk is None:
        yield None
        return

    if hasattr(sentry_sdk, "set_conversation_id"):
        try:
            sentry_sdk.set_conversation_id(conversation_id)
        except Exception:
            pass

    span_name = f"invoke_agent {agent_name}"
    with _open_span(op="gen_ai.invoke_agent", name=span_name, root_if_none=True) as span:
        if span is not None:
            set_span_attr(span, "gen_ai.operation.name", "invoke_agent")
            set_span_attr(span, "gen_ai.agent.name", agent_name)
            set_span_attr(span, "gen_ai.conversation.id", conversation_id)
            for key, value in extra_data.items():
                if value is not None:
                    set_span_attr(span, key, value)
        yield span


@contextmanager
def start_chat_span(model: str, system: str) -> Iterator[Any]:
    """Start a gen_ai.chat span for a single LLM inference call.

    CRITICAL: Exit this context manager BEFORE starting any gen_ai.execute_tool
    span so chat and tool spans remain siblings under gen_ai.invoke_agent.
    """
    if sentry_sdk is None:
        yield None
        return

    with _open_span(op="gen_ai.chat", name=f"chat {model}") as span:
        if span is not None:
            set_span_attr(span, "gen_ai.operation.name", "chat")
            set_span_attr(span, "gen_ai.request.model", model)
            set_span_attr(span, "gen_ai.system", system)
        yield span


@contextmanager
def start_tool_span(
    tool_name: str,
    tool_args: dict[str, Any] | str | None = None,
    description: str | None = None,
) -> Iterator[Any]:
    """Start a gen_ai.execute_tool span for a single tool execution."""
    if sentry_sdk is None:
        yield None
        return

    with _open_span(op="gen_ai.execute_tool", name=f"execute_tool {tool_name}") as span:
        if span is not None:
            set_span_attr(span, "gen_ai.operation.name", "execute_tool")
            set_span_attr(span, "gen_ai.tool.name", tool_name)
            if description:
                set_span_attr(span, "gen_ai.tool.description", description)
            if tool_args is not None:
                serialized = (
                    tool_args
                    if isinstance(tool_args, str)
                    else json.dumps(tool_args, default=str)
                )
                set_span_attr(span, "gen_ai.tool.input", serialized[:2000])
        yield span
