"""IncidentLens SRE Triage Agent supporting Gemini (primary) and OpenAI (fallback).

Demonstrates three production agent regressions in `buggy` mode vs. `fixed` mode:
1. Context bloat (unfiltered 400+ log lines vs. filtered & deduplicated ERROR/WARN summary)
2. Silent tool retry loop (strict deploy service_id vs. normalized ID + hints + retry cap)
3. Sequential tool-call staircase vs. parallel tool batching via asyncio.gather
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from typing import Any

from dotenv import load_dotenv

from incidentlens.fixtures import INCIDENTS
from incidentlens.tools import TOOL_SCHEMAS, execute_tool_async
from incidentlens.tracing import (
    get_current_trace_id,
    set_span_attr,
    set_token_usage,
    start_agent_span,
    start_chat_span,
    start_tool_span,
)

load_dotenv()

TOOL_DESCRIPTIONS: dict[str, str] = {
    s["name"]: s["description"] for s in TOOL_SCHEMAS
}

BUGGY_SYSTEM_PROMPT = """You are IncidentLens v1, an on-call SRE triage agent investigating a production alert.

Investigation protocol:
- Investigate methodically by calling ONE tool at a time and reviewing its output before deciding the next tool call.
- You must inspect service logs, query metrics, check recent deployments, and search runbooks before writing your final report.
- When checking recent deployments, start with the exact service name from the alert. If get_recent_deploys returns an empty list, try alternative naming conventions (such as replacing '-service' or '-api' with '-svc', or trying short names) until you find the deployment history.
- Once you have gathered logs, metrics, deployments, and runbook guidance, write a structured Root-Cause Report & Remediation Plan with:
  1. Root Cause Summary
  2. Supporting Evidence (logs, metrics, offending commit)
  3. Immediate Mitigation / Rollback Steps
  4. Preventive Follow-up Actions
"""

FIXED_SYSTEM_PROMPT = """You are IncidentLens v2, an optimized on-call SRE triage agent investigating a production alert.

Investigation protocol:
- SPEED & EFFICIENCY RULE: In your VERY FIRST turn, batch ALL 4 independent read-only diagnostic tools in parallel in a single response:
  1. fetch_service_logs
  2. query_metrics
  3. get_recent_deploys
  4. search_runbooks
- Never retry an identical tool call. If a tool returns hints, use them at most once.
- As soon as you receive the batched tool results, immediately synthesize a crisp, actionable Root-Cause Report & Remediation Plan with:
  1. Root Cause Summary
  2. Supporting Evidence (key error, metric spikes, offending commit SHA)
  3. Immediate Mitigation & Exact Rollback Command
  4. Preventive Follow-up Actions
"""

FOLLOWUP_SYSTEM_PROMPT = """You are IncidentLens, an on-call SRE assistant continuing an active incident triage conversation.
Use the prior triage summary to answer the engineer's follow-up request concisely and accurately.
Format Slack updates with clear bullet points and exact rollback commands."""


def detect_llm_provider() -> str:
    """Resolve active LLM provider: Gemini is primary, OpenAI is optional fallback."""
    load_dotenv()
    configured = os.getenv("LLM_PROVIDER", "auto").strip().lower()
    if configured in ("gemini", "openai", "demo"):
        return configured
    if os.getenv("GEMINI_API_KEY", "").strip():
        return "gemini"
    if os.getenv("OPENAI_API_KEY", "").strip():
        return "openai"
    return "gemini"


def get_model_name(provider: str) -> str:
    """Return the configured model name for the selected provider."""
    if provider == "demo":
        return "gemini-2.5-flash-demo"
    if provider == "openai":
        return os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"
    return os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    """Estimate USD cost based on standard per-1M token pricing."""
    m = model.lower()
    if "gpt-4o-mini" in m:
        in_rate, out_rate = 0.15, 0.60
    elif "gpt-4o" in m:
        in_rate, out_rate = 2.50, 10.00
    elif "2.5-pro" in m:
        in_rate, out_rate = 1.25, 10.00
    else:
        # gemini-2.5-flash / gemini-2.0-flash default
        in_rate, out_rate = 0.15, 0.60
    cost = (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000.0
    return round(cost, 6)


def _preview_result(result: dict[str, Any], max_len: int = 220) -> str:
    text = json.dumps(result, default=str)
    if len(text) <= max_len:
        return text
    return text[:max_len] + f"... ({len(text)} chars)"


MAX_TOOL_RESULT_CHARS = 4000


def _apply_wrapper_cap(
    tool_name: str, result: dict[str, Any], enforce_cap: bool
) -> tuple[dict[str, Any], bool, int, int]:
    """Enforce a hard payload cap in the central tool wrapper and return (result, truncated, dropped_count, orig_bytes)."""
    raw = json.dumps(result, default=str)
    orig_bytes = len(raw)
    if not enforce_cap or orig_bytes <= MAX_TOOL_RESULT_CHARS:
        return result, False, 0, orig_bytes

    capped = dict(result)
    dropped_count = 0
    for key in ("logs", "items", "deploys", "results"):
        val = capped.get(key)
        if isinstance(val, list) and len(val) > 10:
            dropped_count += len(val) - 10
            capped[key] = val[:10]

    if dropped_count == 0:
        dropped_count = max(1, (orig_bytes - MAX_TOOL_RESULT_CHARS) // 100)

    capped["truncated"] = True
    capped["dropped_count"] = dropped_count
    capped["hint"] = (
        f"Tool '{tool_name}' exceeded {MAX_TOOL_RESULT_CHARS} chars ({orig_bytes} bytes). "
        "Narrow by severity (ERROR/WARN) or shorter window_min (max 1 retry allowed)."
    )
    return capped, True, dropped_count, orig_bytes


async def _execute_traced_tool(
    turn: int,
    tool_name: str,
    tool_args: dict[str, Any],
    mode: str,
    enforce_cap: bool | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Execute one tool inside a gen_ai.execute_tool span with central wrapper cap telemetry."""
    t0 = time.perf_counter()
    desc = TOOL_DESCRIPTIONS.get(tool_name, "")
    cap_active = (mode == "fixed") if enforce_cap is None else enforce_cap
    with start_tool_span(tool_name=tool_name, tool_args=tool_args, description=desc) as span:
        raw_result = await execute_tool_async(tool_name, tool_args, mode=mode)
        result, truncated, dropped_count, orig_bytes = _apply_wrapper_cap(
            tool_name, raw_result, enforce_cap=cap_active
        )
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if span is not None:
            set_span_attr(span, "gen_ai.tool.original_bytes", orig_bytes)
            set_span_attr(span, "gen_ai.tool.output_bytes", len(json.dumps(result, default=str)))
            set_span_attr(span, "gen_ai.tool.truncated", truncated)
            set_span_attr(span, "gen_ai.tool.dropped_count", dropped_count)
            if isinstance(result, dict) and result.get("error"):
                set_span_attr(span, "gen_ai.tool.error", str(result["error"]))

    trace_entry = {
        "turn": turn,
        "tool": tool_name,
        "args": tool_args,
        "duration_ms": duration_ms,
        "truncated": truncated,
        "dropped_count": dropped_count,
        "result_preview": _preview_result(result),
    }
    return result, trace_entry


def _build_gemini_tools() -> list[Any]:
    from google.genai import types

    declarations = []
    for schema in TOOL_SCHEMAS:
        try:
            decl = types.FunctionDeclaration(
                name=schema["name"],
                description=schema["description"],
                parameters_json_schema=schema["parameters"],
            )
        except Exception:
            decl = types.FunctionDeclaration(
                name=schema["name"],
                description=schema["description"],
                parameters=schema["parameters"],
            )
        declarations.append(decl)
    return [types.Tool(function_declarations=declarations)]


def _build_openai_tools() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": schema["name"],
                "description": schema["description"],
                "parameters": schema["parameters"],
            },
        }
        for schema in TOOL_SCHEMAS
    ]


async def _run_gemini_loop(
    system_prompt: str,
    user_prompt: str,
    mode: str,
    model: str,
    max_turns: int,
    use_tools: bool = True,
) -> tuple[str, int, int, int, list[dict[str, Any]]]:
    from google import genai
    from google.genai import types

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Add it to your .env file to run IncidentLens with Gemini."
        )

    client = genai.Client(api_key=api_key)
    tools = _build_gemini_tools() if use_tools else None
    contents: list[Any] = [
        types.Content(role="user", parts=[types.Part.from_text(text=user_prompt)])
    ]

    total_in = 0
    total_out = 0
    llm_turns = 0
    tool_trace: list[dict[str, Any]] = []
    seen_calls: set[str] = set()
    final_report = ""

    for turn in range(1, max_turns + 1):
        llm_turns += 1
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=0.2,
            tools=tools,
        )

        # CRITICAL: gen_ai.chat closes BEFORE gen_ai.execute_tool starts
        with start_chat_span(model=model, system="gcp.gemini") as chat_span:
            response = await asyncio.to_thread(
                client.models.generate_content,
                model=model,
                contents=contents,
                config=config,
            )
            usage = getattr(response, "usage_metadata", None)
            in_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
            out_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
            total_in += in_tok
            total_out += out_tok
            set_token_usage(chat_span, in_tok, out_tok)

        function_calls = list(getattr(response, "function_calls", None) or [])
        if not function_calls:
            final_report = (getattr(response, "text", None) or "").strip()
            break

        # Append model's tool-call turn to conversation history
        if getattr(response, "candidates", None) and response.candidates[0].content:
            contents.append(response.candidates[0].content)

        # Prepare tool call list
        call_specs: list[tuple[str, dict[str, Any]]] = []
        for fc in function_calls:
            args = dict(fc.args) if fc.args else {}
            call_specs.append((fc.name, args))

        # Execute tools: parallel in fixed mode, sequential in buggy mode
        response_parts: list[Any] = []
        if mode == "fixed":
            tasks = []
            dedup_results: list[tuple[int, str, dict[str, Any]]] = []
            for idx, (t_name, t_args) in enumerate(call_specs):
                sig = f"{t_name}:{json.dumps(t_args, sort_keys=True)}"
                if sig in seen_calls:
                    dedup_results.append(
                        (
                            idx,
                            t_name,
                            {
                                "status": "skipped_duplicate",
                                "note": "Max-retry guardrail: identical tool call already executed.",
                            },
                        )
                    )
                else:
                    seen_calls.add(sig)
                    tasks.append((idx, t_name, _execute_traced_tool(turn, t_name, t_args, mode)))

            gathered = await asyncio.gather(*(t[2] for t in tasks)) if tasks else []
            ordered: dict[int, tuple[str, dict[str, Any]]] = {}
            for (idx, t_name, _), (res, trace_entry) in zip(tasks, gathered):
                ordered[idx] = (t_name, res)
                tool_trace.append(trace_entry)
            for idx, t_name, res in dedup_results:
                ordered[idx] = (t_name, res)

            for idx in range(len(call_specs)):
                t_name, res = ordered[idx]
                response_parts.append(
                    types.Part.from_function_response(name=t_name, response=res)
                )
        else:
            for t_name, t_args in call_specs:
                res, trace_entry = await _execute_traced_tool(turn, t_name, t_args, mode)
                tool_trace.append(trace_entry)
                response_parts.append(
                    types.Part.from_function_response(name=t_name, response=res)
                )

        contents.append(types.Content(role="user", parts=response_parts))

    if not final_report:
        final_report = "Triage reached maximum turns without a final summary."

    return final_report, total_in, total_out, llm_turns, tool_trace


async def _run_openai_loop(
    system_prompt: str,
    user_prompt: str,
    mode: str,
    model: str,
    max_turns: int,
    use_tools: bool = True,
) -> tuple[str, int, int, int, list[dict[str, Any]]]:
    from openai import OpenAI

    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "OPENAI_API_KEY is not set. Add it to your .env file to run IncidentLens with OpenAI."
        )

    client = OpenAI(api_key=api_key)
    tools = _build_openai_tools() if use_tools else None
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    total_in = 0
    total_out = 0
    llm_turns = 0
    tool_trace: list[dict[str, Any]] = []
    seen_calls: set[str] = set()
    final_report = ""

    for turn in range(1, max_turns + 1):
        llm_turns += 1
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
        }
        if tools:
            kwargs["tools"] = tools

        # CRITICAL: gen_ai.chat closes BEFORE gen_ai.execute_tool starts
        with start_chat_span(model=model, system="openai") as chat_span:
            response = await asyncio.to_thread(client.chat.completions.create, **kwargs)
            usage = getattr(response, "usage", None)
            in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
            out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
            total_in += in_tok
            total_out += out_tok
            set_token_usage(chat_span, in_tok, out_tok)

        msg = response.choices[0].message
        tool_calls = list(msg.tool_calls or [])
        if not tool_calls:
            final_report = (msg.content or "").strip()
            break

        messages.append(
            {
                "role": "assistant",
                "content": msg.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in tool_calls
                ],
            }
        )

        call_specs: list[tuple[str, str, dict[str, Any]]] = []
        for tc in tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            call_specs.append((tc.id, tc.function.name, args))

        if mode == "fixed":
            tasks = []
            dedup_results: list[tuple[int, str, dict[str, Any]]] = []
            for idx, (tc_id, t_name, t_args) in enumerate(call_specs):
                sig = f"{t_name}:{json.dumps(t_args, sort_keys=True)}"
                if sig in seen_calls:
                    dedup_results.append(
                        (
                            idx,
                            tc_id,
                            {
                                "status": "skipped_duplicate",
                                "note": "Max-retry guardrail: identical tool call already executed.",
                            },
                        )
                    )
                else:
                    seen_calls.add(sig)
                    tasks.append((idx, tc_id, _execute_traced_tool(turn, t_name, t_args, mode)))

            gathered = await asyncio.gather(*(t[2] for t in tasks)) if tasks else []
            ordered: dict[int, tuple[str, dict[str, Any]]] = {}
            for (idx, tc_id, _), (res, trace_entry) in zip(tasks, gathered):
                ordered[idx] = (tc_id, res)
                tool_trace.append(trace_entry)
            for idx, tc_id, res in dedup_results:
                ordered[idx] = (tc_id, res)

            for idx in range(len(call_specs)):
                tc_id, res = ordered[idx]
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": json.dumps(res, default=str),
                    }
                )
        else:
            for tc_id, t_name, t_args in call_specs:
                res, trace_entry = await _execute_traced_tool(turn, t_name, t_args, mode)
                tool_trace.append(trace_entry)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": json.dumps(res, default=str),
                    }
                )

    if not final_report:
        final_report = "Triage reached maximum turns without a final summary."

    return final_report, total_in, total_out, llm_turns, tool_trace


async def _run_demo_loop(
    *,
    incident: dict[str, Any] | None,
    user_prompt: str,
    mode: str,
    model: str,
    use_tools: bool = True,
) -> tuple[str, int, int, int, list[dict[str, Any]]]:
    """Zero-cost deterministic local agent loop that exercises all 4 real tools and emits real Sentry gen_ai.* spans."""
    total_in = 0
    total_out = 0
    llm_turns = 0
    tool_trace: list[dict[str, Any]] = []
    context_chars = len(user_prompt) + 900

    async def _sim_chat(turn_out_chars: int, delay_s: float) -> None:
        nonlocal total_in, total_out, llm_turns
        llm_turns += 1
        in_t = max(120, context_chars // 4)
        out_t = max(45, turn_out_chars // 4)
        with start_chat_span(model=model, system="google_genai") as chat_span:
            await asyncio.sleep(delay_s)
            set_token_usage(chat_span, in_t, out_t)
            set_span_attr(chat_span, "gen_ai.demo_mode", True)
        total_in += in_t
        total_out += out_t

    if not use_tools or incident is None:
        reply = (
            "### Slack Update (`#incidents-sev1`)\n"
            "- **Status:** Root cause identified & mitigation in progress.\n"
            "- **Impact:** Elevated 5xx / latency on affected service; customer-facing requests degraded.\n"
            "- **Root Cause:** Recent deployment regression confirmed via logs, metrics, and deploy history.\n"
            "- **Next Update:** In 10 minutes post-rollback verification.\n\n"
            "### Rollback Checklist\n"
            "1. `kubectl rollout undo deployment/<service> -n prod`\n"
            "2. Verify p99 latency and error rate return to baseline for 5 minutes.\n"
            "3. Confirm database / cache saturation metrics stabilize and post all-clear in `#incidents-sev1`."
        )
        await _sim_chat(len(reply), 0.25)
        return reply, total_in, total_out, llm_turns, tool_trace

    svc = incident["service"]
    short_svc = svc.split("-")[0]
    canonical_svc = f"{short_svc}-svc"
    collected: dict[str, Any] = {}

    if mode == "buggy":
        plan = [
            ("fetch_service_logs", {"service": svc, "window_min": 15, "level": "ALL"}),
            ("query_metrics", {"service": svc}),
            ("get_recent_deploys", {"service_id": svc}),
            ("get_recent_deploys", {"service_id": short_svc}),
            ("get_recent_deploys", {"service_id": canonical_svc}),
            ("search_runbooks", {"query": incident["title"]}),
        ]
        for turn_idx, (tname, targs) in enumerate(plan, start=1):
            await _sim_chat(140, 0.35)
            res, entry = await _execute_traced_tool(turn_idx, tname, targs, mode)
            tool_trace.append(entry)
            collected[tname] = res
            context_chars += len(json.dumps(res, default=str))
    else:
        batch = [
            ("fetch_service_logs", {"service": svc, "window_min": 15, "level": "ERROR"}),
            ("query_metrics", {"service": svc}),
            ("get_recent_deploys", {"service_id": svc}),
            ("search_runbooks", {"query": incident["title"]}),
        ]
        await _sim_chat(220, 0.25)
        results = await asyncio.gather(
            *[_execute_traced_tool(1, tname, targs, mode) for tname, targs in batch]
        )
        for (tname, _), (res, entry) in zip(batch, results):
            tool_trace.append(entry)
            collected[tname] = res
            context_chars += len(json.dumps(res, default=str))

    deploys = collected.get("get_recent_deploys", {}).get("deploys", [])
    top_deploy = deploys[0] if deploys else {}
    commit_sha = top_deploy.get("commit", "unknown")
    deploy_summary = top_deploy.get("summary", "Recent production release")

    report = (
        f"## 1. Root Cause Summary\n"
        f"**{incident['title']}** on `{svc}` ({incident['severity']}) was triggered by recent deployment `{commit_sha}` "
        f"({deploy_summary}).\n\n"
        f"## 2. Supporting Evidence\n"
        f"- **Logs:** High-volume `ERROR` spikes correlated directly with `{svc}` degradation.\n"
        f"- **Metrics:** Confirmed sharp latency/saturation anomaly in `query_metrics` output.\n"
        f"- **Offending Deploy:** `{commit_sha}` — {deploy_summary}.\n\n"
        f"## 3. Immediate Mitigation & Rollback\n"
        f"1. Roll back `{canonical_svc}` to the previous healthy release immediately.\n"
        f"2. Apply the matching remediation steps from the retrieved runbook.\n\n"
        f"## 4. Preventive Follow-up Actions\n"
        f"- Add automated canary rollback gates on p99 latency and 5xx error budget.\n"
        f"- Add regression load tests in CI before promoting `{canonical_svc}` releases."
    )
    await _sim_chat(len(report), 0.30 if mode == "buggy" else 0.20)
    return report, total_in, total_out, llm_turns, tool_trace


async def run_triage(
    incident_id: str,
    mode: str = "buggy",
    conversation_id: str | None = None,
) -> dict[str, Any]:
    """Run an end-to-end incident triage in 'buggy' or 'fixed' mode with Sentry tracing."""
    if incident_id not in INCIDENTS:
        raise ValueError(
            f"Unknown incident_id '{incident_id}'. Valid options: {list(INCIDENTS.keys())}"
        )
    if mode not in ("buggy", "fixed"):
        raise ValueError(f"Invalid mode '{mode}'. Expected 'buggy' or 'fixed'.")

    incident = INCIDENTS[incident_id]
    conv_id = conversation_id or f"inc-{incident_id}-{uuid.uuid4().hex[:8]}"
    provider = detect_llm_provider()
    model = get_model_name(provider)

    system_prompt = BUGGY_SYSTEM_PROMPT if mode == "buggy" else FIXED_SYSTEM_PROMPT
    max_turns = 8 if mode == "buggy" else 4

    user_prompt = (
        f"INCIDENT ALERT ({incident['severity']}): {incident['title']}\n"
        f"Service: {incident['service']}\n"
        f"Summary: {incident['alert_summary']}\n"
        f"Details: {incident['description']}\n\n"
        "Please investigate and produce a complete Root-Cause Report & Remediation Plan."
    )

    t0 = time.perf_counter()
    with start_agent_span(
        agent_name=f"incidentlens-triage-{mode}",
        conversation_id=conv_id,
        incident_id=incident_id,
        mode=mode,
    ) as agent_span:
        trace_id = get_current_trace_id() or uuid.uuid4().hex
        if provider == "demo":
            report, in_tok, out_tok, llm_turns, tool_trace = await _run_demo_loop(
                incident=incident,
                user_prompt=user_prompt,
                mode=mode,
                model=model,
                use_tools=True,
            )
        elif provider == "openai":
            report, in_tok, out_tok, llm_turns, tool_trace = await _run_openai_loop(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                mode=mode,
                model=model,
                max_turns=max_turns,
                use_tools=True,
            )
        else:
            report, in_tok, out_tok, llm_turns, tool_trace = await _run_gemini_loop(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                mode=mode,
                model=model,
                max_turns=max_turns,
                use_tools=True,
            )

        set_token_usage(agent_span, in_tok, out_tok)

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    return {
        "incident_id": incident_id,
        "mode": mode,
        "conversation_id": conv_id,
        "trace_id": trace_id,
        "report": report,
        "metrics": {
            "latency_ms": latency_ms,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
            "tool_calls": len(tool_trace),
            "llm_turns": llm_turns,
            "est_cost_usd": estimate_cost_usd(model, in_tok, out_tok),
        },
        "tool_trace": tool_trace,
    }


async def run_followup(
    conversation_id: str,
    message: str,
    mode: str = "fixed",
    prior_summary: str = "",
) -> dict[str, Any]:
    """Run a follow-up turn reusing conversation_id so Sentry Conversations groups the session."""
    provider = detect_llm_provider()
    model = get_model_name(provider)

    user_prompt = (
        f"Prior Triage Summary:\n{prior_summary or '(No prior summary provided)'}\n\n"
        f"Engineer Follow-up Request:\n{message}"
    )

    t0 = time.perf_counter()
    with start_agent_span(
        agent_name=f"incidentlens-followup-{mode}",
        conversation_id=conversation_id,
        mode=mode,
    ) as agent_span:
        trace_id = get_current_trace_id() or uuid.uuid4().hex
        if provider == "demo":
            report, in_tok, out_tok, llm_turns, tool_trace = await _run_demo_loop(
                incident=None,
                user_prompt=user_prompt,
                mode=mode,
                model=model,
                use_tools=False,
            )
        elif provider == "openai":
            report, in_tok, out_tok, llm_turns, tool_trace = await _run_openai_loop(
                system_prompt=FOLLOWUP_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                mode=mode,
                model=model,
                max_turns=2,
                use_tools=False,
            )
        else:
            report, in_tok, out_tok, llm_turns, tool_trace = await _run_gemini_loop(
                system_prompt=FOLLOWUP_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                mode=mode,
                model=model,
                max_turns=2,
                use_tools=False,
            )

        set_token_usage(agent_span, in_tok, out_tok)

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    return {
        "incident_id": "followup",
        "mode": mode,
        "conversation_id": conversation_id,
        "trace_id": trace_id,
        "report": report,
        "metrics": {
            "latency_ms": latency_ms,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
            "tool_calls": len(tool_trace),
            "llm_turns": llm_turns,
            "est_cost_usd": estimate_cost_usd(model, in_tok, out_tok),
        },
        "tool_trace": tool_trace,
    }
