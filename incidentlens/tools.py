"""Diagnostic tools for IncidentLens with buggy (v1) vs. optimized (v2) modes.

Provides:
- TOOL_SCHEMAS: Provider-agnostic JSON Schema definitions for LLM function calling.
- 4 sync tool functions: fetch_service_logs, query_metrics, get_recent_deploys, search_runbooks.
- execute_tool(name, args, mode="buggy"): Synchronous dispatcher with simulated I/O latency.
- execute_tool_async(name, args, mode="buggy"): Async dispatcher using asyncio.sleep for true
  parallel execution via asyncio.gather in optimized mode.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from incidentlens.fixtures import (
    CANONICAL_DEPLOY_KEYS,
    DEPLOYS_FIXTURES,
    METRICS_FIXTURES,
    RUNBOOKS_FIXTURES,
    SERVICE_TO_CANONICAL,
    get_service_logs_fixture,
)

DEFAULT_IO_LATENCY_SEC = 0.35

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "fetch_service_logs",
        "description": (
            "Fetch recent application logs for a production service to inspect errors, "
            "warnings, and stacktraces."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "service": {
                    "type": "string",
                    "description": "Service name (e.g., 'checkout-service', 'payments-api', 'catalog-service').",
                },
                "window_min": {
                    "type": "integer",
                    "description": "Lookback window in minutes (default: 15).",
                },
                "level": {
                    "type": "string",
                    "enum": ["ALL", "ERROR", "WARN", "INFO", "DEBUG"],
                    "description": "Log level filter (default: 'ALL').",
                },
            },
            "required": ["service"],
        },
    },
    {
        "name": "query_metrics",
        "description": (
            "Query time-series observability metrics (p99 latency, error rate, DB connections, "
            "CPU utilization, cache hit rate) for a service."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "service": {
                    "type": "string",
                    "description": "Service name (e.g., 'checkout-service', 'payments-api', 'catalog-service').",
                },
                "metric_names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Optional subset of metrics to return: p99_latency_ms, error_rate_pct, "
                        "db_connections_active, db_connections_max, cpu_utilization_pct, cache_hit_rate_pct."
                    ),
                },
            },
            "required": ["service"],
        },
    },
    {
        "name": "get_recent_deploys",
        "description": (
            "Retrieve recent production deployments, commit SHAs, diff snippets, and rollback "
            "commands for a service."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "service_id": {
                    "type": "string",
                    "description": "Service identifier to look up recent deployments for.",
                },
            },
            "required": ["service_id"],
        },
    },
    {
        "name": "search_runbooks",
        "description": (
            "Search internal SRE incident runbooks for diagnosis steps, mitigation playbooks, "
            "and escalation channels."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords describing the incident symptoms or service (e.g., 'db pool exhaustion', 'regex cpu', 'redis cache stampede').",
                },
            },
            "required": ["query"],
        },
    },
]


def _normalize_service_id(service_id: str) -> str:
    """Normalize service names like 'checkout-service' or 'payments-api' to canonical '*-svc'."""
    raw = (service_id or "").strip().lower()
    if raw in SERVICE_TO_CANONICAL:
        return SERVICE_TO_CANONICAL[raw]
    normalized = re.sub(r"-(service|api)$", "-svc", raw)
    return normalized


def fetch_service_logs(
    service: str,
    window_min: int = 15,
    level: str = "ALL",
    mode: str = "buggy",
) -> dict[str, Any]:
    """Fetch logs for a service.

    - buggy mode: returns 420+ unfiltered raw JSON log lines (causing ~10x token explosion).
    - fixed mode: filters to ERROR/WARN, deduplicates repeated stacktraces, and caps to a
      concise high-signal summary.
    """
    all_logs = get_service_logs_fixture(service)
    if not all_logs:
        return {
            "service": service,
            "window_min": window_min,
            "status": "not_found",
            "logs": [],
            "hint": "Valid services: checkout-service, payments-api, catalog-service",
        }

    if mode == "buggy":
        # Bug #1: Dumps all 420+ unfiltered DEBUG/INFO/WARN/ERROR raw JSON log lines into LLM context.
        raw_lines = [json.dumps(entry) for entry in all_logs]
        return {
            "service": service,
            "window_min": window_min,
            "level_requested": level,
            "total_lines": len(raw_lines),
            "raw_logs": raw_lines,
        }

    # Fixed mode: filter to ERROR/WARN (unless specifically narrowed to ERROR or WARN),
    # deduplicate identical stacktraces, and return concise structured summary.
    allowed_levels = {"ERROR", "WARN"}
    if level.upper() in {"ERROR", "WARN"}:
        allowed_levels = {level.upper()}

    filtered = [entry for entry in all_logs if entry["level"] in allowed_levels]
    deduped_errors: dict[str, dict[str, Any]] = {}
    summary_entries: list[dict[str, Any]] = []

    for entry in filtered:
        stack = entry.get("stacktrace")
        if stack:
            key = f"{entry['component']}::{stack}"
            if key not in deduped_errors:
                deduped_errors[key] = {
                    "level": entry["level"],
                    "component": entry["component"],
                    "message": entry["message"],
                    "stacktrace": stack,
                    "occurrences": 1,
                    "first_seen": entry["timestamp"],
                    "last_seen": entry["timestamp"],
                    "sample_pods": [entry["pod"]],
                }
            else:
                rec = deduped_errors[key]
                rec["occurrences"] += 1
                rec["last_seen"] = entry["timestamp"]
                if entry["pod"] not in rec["sample_pods"] and len(rec["sample_pods"]) < 3:
                    rec["sample_pods"].append(entry["pod"])
        else:
            summary_entries.append(
                {
                    "timestamp": entry["timestamp"],
                    "level": entry["level"],
                    "component": entry["component"],
                    "message": entry["message"],
                }
            )

    return {
        "service": service,
        "window_min": window_min,
        "total_scanned_lines": len(all_logs),
        "dropped_noise_lines": len(all_logs) - len(filtered),
        "signal_events": summary_entries[:10],
        "deduplicated_stacktraces": list(deduped_errors.values())[:5],
    }


def query_metrics(
    service: str,
    metric_names: list[str] | None = None,
    mode: str = "buggy",
) -> dict[str, Any]:
    """Return time-series metrics and anomalies for a service."""
    canonical = _normalize_service_id(service)
    fixture = METRICS_FIXTURES.get(canonical)
    if not fixture:
        return {
            "service": service,
            "status": "not_found",
            "metrics": {},
            "hint": "Valid services: checkout-service, payments-api, catalog-service",
        }

    metrics_data = fixture["metrics"]
    if metric_names:
        selected = {k: v for k, v in metrics_data.items() if k in metric_names}
        if selected:
            metrics_data = selected

    return {
        "service": fixture["service"],
        "window_min": fixture["window_min"],
        "timestamps": fixture["timestamps"],
        "metrics": metrics_data,
        "anomalies": fixture["anomalies"],
    }


def get_recent_deploys(
    service_id: str,
    mode: str = "buggy",
) -> dict[str, Any]:
    """Retrieve recent deployments for a service.

    - buggy mode: requires exact canonical key ('checkout-svc', 'payments-svc', 'catalog-svc').
      Returns {"deploys": [], "status": "ok"} silently on mismatch (triggering retry loops).
    - fixed mode: normalizes '-service'/'-api' -> '-svc' and returns valid-service hints on miss.
    """
    if mode == "buggy":
        # Bug #2: Strict key lookup with silent empty-list response on mismatch.
        deploys = DEPLOYS_FIXTURES.get(service_id, [])
        return {
            "service_id": service_id,
            "deploys": deploys,
            "status": "ok",
        }

    canonical = _normalize_service_id(service_id)
    deploys = DEPLOYS_FIXTURES.get(canonical)
    if deploys is None:
        return {
            "service_id": service_id,
            "normalized_service_id": canonical,
            "deploys": [],
            "status": "not_found",
            "valid_service_ids": CANONICAL_DEPLOY_KEYS,
            "hint": f"Unknown service_id '{service_id}'. Try one of: {', '.join(CANONICAL_DEPLOY_KEYS)}",
        }

    return {
        "service_id": canonical,
        "requested_service_id": service_id,
        "deploys": deploys,
        "status": "ok",
    }


def search_runbooks(
    query: str,
    mode: str = "buggy",
) -> dict[str, Any]:
    """Search incident runbooks by keyword overlap."""
    tokens = {tok for tok in re.split(r"[^a-z0-9]+", (query or "").lower()) if len(tok) >= 2}
    scored: list[tuple[int, dict[str, Any]]] = []

    for rb in RUNBOOKS_FIXTURES:
        haystack = " ".join(
            [
                rb["title"],
                rb["service"],
                " ".join(rb["tags"]),
                rb["symptoms"],
            ]
        ).lower()
        score = sum(1 for tok in tokens if tok in haystack)
        if score > 0:
            scored.append((score, rb))

    scored.sort(key=lambda item: item[0], reverse=True)
    matches = [rb for _, rb in scored[:2]]
    if not matches:
        matches = RUNBOOKS_FIXTURES[:1]

    return {
        "query": query,
        "match_count": len(matches),
        "runbooks": matches,
    }


_TOOL_DISPATCH = {
    "fetch_service_logs": fetch_service_logs,
    "query_metrics": query_metrics,
    "get_recent_deploys": get_recent_deploys,
    "search_runbooks": search_runbooks,
}


def execute_tool(
    name: str,
    args: dict[str, Any] | None = None,
    mode: str = "buggy",
    simulate_io: bool = True,
) -> dict[str, Any]:
    """Synchronously execute a diagnostic tool by name with simulated I/O latency."""
    if simulate_io:
        time.sleep(DEFAULT_IO_LATENCY_SEC)

    fn = _TOOL_DISPATCH.get(name)
    if fn is None:
        return {"error": f"Unknown tool '{name}'", "available_tools": list(_TOOL_DISPATCH.keys())}

    kwargs = dict(args or {})
    kwargs["mode"] = mode
    return fn(**kwargs)


async def execute_tool_async(
    name: str,
    args: dict[str, Any] | None = None,
    mode: str = "buggy",
    simulate_io: bool = True,
) -> dict[str, Any]:
    """Asynchronously execute a diagnostic tool by name (non-blocking for asyncio.gather)."""
    if simulate_io:
        await asyncio.sleep(DEFAULT_IO_LATENCY_SEC)

    fn = _TOOL_DISPATCH.get(name)
    if fn is None:
        return {"error": f"Unknown tool '{name}'", "available_tools": list(_TOOL_DISPATCH.keys())}

    kwargs = dict(args or {})
    kwargs["mode"] = mode
    return fn(**kwargs)
