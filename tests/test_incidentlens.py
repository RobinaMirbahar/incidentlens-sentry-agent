"""Unit and integration tests for IncidentLens (no live API keys required)."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import app
from incidentlens.fixtures import (
    DEPLOYS_FIXTURES,
    INCIDENTS,
    METRICS_FIXTURES,
    RUNBOOKS_FIXTURES,
    get_service_logs_fixture,
)
from incidentlens.tools import (
    TOOL_SCHEMAS,
    execute_tool,
    execute_tool_async,
    fetch_service_logs,
    get_recent_deploys,
    query_metrics,
    search_runbooks,
)
from incidentlens.tracing import (
    flush_sentry,
    get_current_trace_id,
    init_sentry,
    is_sentry_configured,
    set_token_usage,
    start_agent_span,
    start_chat_span,
    start_tool_span,
)


# ---------------------------------------------------------------------------
# 1. Fixture tests
# ---------------------------------------------------------------------------


def test_all_three_incidents_load_cleanly():
    expected_ids = {"db_pool_exhaustion", "bad_deploy_regex", "redis_cache_stampede"}
    assert set(INCIDENTS.keys()) == expected_ids

    for inc_id, inc in INCIDENTS.items():
        assert inc["id"] == inc_id
        assert inc["title"]
        assert inc["severity"]
        assert inc["service"]
        assert inc["canonical_deploy_key"]
        assert inc["alert_summary"]
        assert inc["description"]

        # Verify corresponding telemetry fixtures exist
        logs = get_service_logs_fixture(inc["service"])
        assert len(logs) >= 400
        assert inc["canonical_deploy_key"] in METRICS_FIXTURES
        assert inc["canonical_deploy_key"] in DEPLOYS_FIXTURES

    assert len(RUNBOOKS_FIXTURES) >= 3


# ---------------------------------------------------------------------------
# 2. Tool tests (buggy vs fixed mode)
# ---------------------------------------------------------------------------


def test_tool_schemas_defined():
    names = {schema["name"] for schema in TOOL_SCHEMAS}
    assert names == {
        "fetch_service_logs",
        "query_metrics",
        "get_recent_deploys",
        "search_runbooks",
    }


def test_fetch_service_logs_buggy_vs_fixed():
    buggy = fetch_service_logs("checkout-service", window_min=15, level="ALL", mode="buggy")
    fixed = fetch_service_logs("checkout-service", window_min=15, level="ALL", mode="fixed")

    # Buggy mode dumps 400+ raw unfiltered log lines (token explosion)
    assert buggy["total_lines"] >= 400
    assert len(json.dumps(buggy)) > len(json.dumps(fixed)) * 5

    # Fixed mode filters to ERROR/WARN and deduplicates stacktraces
    assert len(json.dumps(fixed)) < 15000


def test_get_recent_deploys_buggy_vs_fixed():
    # Buggy mode: alert service name "checkout-service" mismatches "checkout-svc" -> empty 200 OK
    buggy_miss = get_recent_deploys("checkout-service", mode="buggy")
    assert buggy_miss["status"] == "ok"
    assert buggy_miss["deploys"] == []

    # Buggy mode succeeds only with exact canonical key
    buggy_hit = get_recent_deploys("checkout-svc", mode="buggy")
    assert len(buggy_hit["deploys"]) >= 1

    # Fixed mode: normalizes "checkout-service" -> "checkout-svc"
    fixed_hit = get_recent_deploys("checkout-service", mode="fixed")
    assert len(fixed_hit["deploys"]) >= 1

    # Fixed mode also normalizes "-api" -> "-svc"
    fixed_api = get_recent_deploys("payments-api", mode="fixed")
    assert len(fixed_api["deploys"]) >= 1

    # Fixed mode returns valid-service hints on unknown service
    fixed_miss = get_recent_deploys("unknown-service", mode="fixed")
    assert fixed_miss["deploys"] == []
    assert "valid_service_ids" in fixed_miss or "hint" in fixed_miss


def test_query_metrics_and_search_runbooks():
    metrics = query_metrics("checkout-service", mode="fixed")
    assert metrics["service"] == "checkout-service"
    assert "metrics" in metrics
    assert len(metrics["metrics"]) >= 1

    runbooks = search_runbooks("connection pool exhaustion", mode="fixed")
    assert "matches" in runbooks or "runbooks" in runbooks
    results = runbooks.get("matches", runbooks.get("runbooks", []))
    assert len(results) >= 1


def test_execute_tool_sync_and_async():
    res_sync = execute_tool(
        "get_recent_deploys",
        {"service_id": "checkout-service"},
        mode="fixed",
        simulate_io=False,
    )
    assert len(res_sync["deploys"]) >= 1

    res_async = asyncio.run(
        execute_tool_async(
            "query_metrics",
            {"service": "payments-api"},
            mode="fixed",
            simulate_io=False,
        )
    )
    assert res_async["service"] == "payments-api"


# ---------------------------------------------------------------------------
# 3. Sentry tracing helper tests (no live DSN required)
# ---------------------------------------------------------------------------


def test_sentry_tracing_helpers_without_dsn(monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    # Helpers must work cleanly as no-ops or safe spans without raising
    with start_agent_span("IncidentLens", conversation_id="conv-test-1", mode="fixed"):
        with start_chat_span(model="gemini-2.5-flash", system="google_genai") as chat_span:
            set_token_usage(chat_span, input_tokens=1200, output_tokens=300)
        with start_tool_span(
            tool_name="query_metrics",
            tool_args={"service": "checkout-service"},
            description="Query service metrics",
        ):
            pass

    # Trace ID helper and flush must not raise
    _ = get_current_trace_id()
    flush_sentry(timeout=1)
    assert isinstance(is_sentry_configured(), bool)
    assert isinstance(init_sentry(), bool)


# ---------------------------------------------------------------------------
# 4. FastAPI endpoint tests (no live API keys required)
# ---------------------------------------------------------------------------


def test_fastapi_health_and_incidents_endpoints():
    client = TestClient(app)

    health_resp = client.get("/api/health")
    assert health_resp.status_code == 200
    health = health_resp.json()
    assert health["status"] == "ok"
    assert "sentry_configured" in health
    assert "llm_provider" in health

    inc_resp = client.get("/api/incidents")
    assert inc_resp.status_code == 200
    incidents = inc_resp.json()
    assert isinstance(incidents, list)
    assert len(incidents) == 3
    returned_ids = {item["id"] for item in incidents}
    assert returned_ids == {"db_pool_exhaustion", "bad_deploy_regex", "redis_cache_stampede"}

    # Unknown incident_id should return 404
    bad_triage = client.post(
        "/api/triage",
        json={"incident_id": "nonexistent_incident", "mode": "fixed"},
    )
    assert bad_triage.status_code == 404


def test_wrapper_cap_truncates_and_sets_dropped_count():
    from incidentlens.agent import MAX_TOOL_RESULT_CHARS, _apply_wrapper_cap

    buggy_logs = fetch_service_logs("checkout-service", window_min=15, level="ALL", mode="buggy")
    capped, truncated, dropped, orig_bytes = _apply_wrapper_cap(
        "fetch_service_logs", buggy_logs, enforce_cap=True
    )
    assert truncated is True
    assert dropped > 0
    assert orig_bytes > MAX_TOOL_RESULT_CHARS
    assert capped["truncated"] is True
    assert capped["dropped_count"] == dropped
    assert "Narrow by severity" in capped["hint"]

    fixed_logs = fetch_service_logs("checkout-service", window_min=15, level="ERROR", mode="fixed")
    clean, clean_trunc, clean_dropped, _ = _apply_wrapper_cap(
        "fetch_service_logs", fixed_logs, enforce_cap=True
    )
    assert clean_trunc is False
    assert clean_dropped == 0
    assert "truncated" not in clean
