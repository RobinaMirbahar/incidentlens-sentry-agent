"""Deterministic production incident fixtures for IncidentLens.

Provides three realistic production incident scenarios with:
- Incident metadata (INCIDENTS)
- 420+ deterministic log entries per service (ERROR/WARN + noisy DEBUG/INFO healthchecks)
- Time-series metrics (p99 latency, error rate, DB connections, CPU, cache hit rate)
- Recent deployment records keyed by canonical deploy ID (*-svc)
- Incident response runbooks
"""

from __future__ import annotations

from typing import Any

INCIDENTS: dict[str, dict[str, Any]] = {
    "db_pool_exhaustion": {
        "id": "db_pool_exhaustion",
        "title": "Checkout 503 Spike & DB Connection Pool Exhaustion",
        "severity": "SEV-1",
        "service": "checkout-service",
        "canonical_deploy_key": "checkout-svc",
        "alert_summary": (
            "[PAGERDUTY SEV-1] checkout-service error_rate=18.4% (threshold 1.0%), "
            "p99_latency=4820ms, db_connections_active=100/100 for 6m."
        ),
        "description": (
            "Customers are seeing HTTP 503 errors during checkout. PgBouncer reports "
            "100% connection pool saturation and queued client wait times exceeding 4s. "
            "Alert fired 12 minutes after a routine checkout deployment."
        ),
    },
    "bad_deploy_regex": {
        "id": "bad_deploy_regex",
        "title": "Payments API CPU 99% & Catastrophic Regex Backtracking",
        "severity": "SEV-1",
        "service": "payments-api",
        "canonical_deploy_key": "payments-svc",
        "alert_summary": (
            "[PAGERDUTY SEV-1] payments-api cpu_utilization=99.2%, "
            "p99_latency=9450ms, error_rate=12.7% (504 Gateway Timeout) across all pods."
        ),
        "description": (
            "Payment authorization requests are timing out at the API gateway. "
            "Worker event loops are blocked at ~100% CPU immediately following a validation "
            "change deployed 8 minutes ago."
        ),
    },
    "redis_cache_stampede": {
        "id": "redis_cache_stampede",
        "title": "Catalog Service Redis Cache Stampede & Origin Overload",
        "severity": "SEV-2",
        "service": "catalog-service",
        "canonical_deploy_key": "catalog-svc",
        "alert_summary": (
            "[PAGERDUTY SEV-2] catalog-service cache_hit_rate dropped from 96.4% to 21.8%, "
            "p99_latency=3150ms, origin DB read replicas at 94% CPU."
        ),
        "description": (
            "Product listing pages are experiencing periodic latency spikes every 5 minutes "
            "accompanied by a sharp collapse in Redis cache hit rate and a surge of identical "
            "origin database queries for top-selling SKUs."
        ),
    },
}

CANONICAL_DEPLOY_KEYS: list[str] = [
    "checkout-svc",
    "payments-svc",
    "catalog-svc",
]

SERVICE_TO_CANONICAL: dict[str, str] = {
    "checkout-service": "checkout-svc",
    "checkout-svc": "checkout-svc",
    "checkout": "checkout-svc",
    "payments-api": "payments-svc",
    "payments-service": "payments-svc",
    "payments-svc": "payments-svc",
    "payments": "payments-svc",
    "catalog-service": "catalog-svc",
    "catalog-svc": "catalog-svc",
    "catalog": "catalog-svc",
}


def _generate_noisy_logs(service: str, count: int = 415) -> list[dict[str, Any]]:
    """Generate deterministic noisy DEBUG/INFO healthcheck and routine logs."""
    noisy_templates = [
        ("DEBUG", "kube-probe", "GET /healthz HTTP/1.1 200 OK duration_ms=1.2 user_agent=kube-probe/1.29"),
        ("DEBUG", "kube-probe", "GET /readyz HTTP/1.1 200 OK duration_ms=0.9 dependencies=ok"),
        ("INFO", "prometheus-scraper", "GET /metrics HTTP/1.1 200 OK bytes_sent=48210 duration_ms=4.1"),
        ("DEBUG", "envoy-sidecar", "upstream_cluster=local_app response_code=200 upstream_service_time=3ms"),
        ("INFO", "otel-collector", "Exported 64 spans to otlp-ingest.internal:4317 batch_ms=12"),
        ("DEBUG", "feature-flags", "Polled LaunchDarkly relay proxy; 0 flag changes detected etag=W/\"84f1a\""),
        ("INFO", "worker-heartbeat", "Heartbeat tick ok; memory_rss_mb=412 open_fds=128 goroutines=44"),
    ]
    logs: list[dict[str, Any]] = []
    for i in range(count):
        level, component, msg = noisy_templates[i % len(noisy_templates)]
        minute = 15 + (i * 14) // count
        second = (i * 17) % 60
        pod_idx = (i % 4) + 1
        logs.append(
            {
                "timestamp": f"2026-05-14T14:{minute:02d}:{second:02d}.{i % 1000:03d}Z",
                "level": level,
                "service": service,
                "component": component,
                "pod": f"{service}-7d9f8c-{pod_idx:02d}",
                "trace_id": f"noise{i:027x}",
                "message": f"{msg} seq={i}",
            }
        )
    return logs


_CHECKOUT_SIGNAL_LOGS: list[dict[str, Any]] = [
    {
        "timestamp": "2026-05-14T14:21:04.112Z",
        "level": "WARN",
        "service": "checkout-service",
        "component": "db-pool",
        "pod": "checkout-service-7d9f8c-01",
        "trace_id": "a1b2c3d4e5f60718293a4b5c6d7e8f01",
        "message": "PgBouncer connection pool utilization at 92/100; checkout_session_acquire_ms=1840",
    },
    {
        "timestamp": "2026-05-14T14:22:18.445Z",
        "level": "ERROR",
        "service": "checkout-service",
        "component": "order-validator",
        "pod": "checkout-service-7d9f8c-02",
        "trace_id": "a1b2c3d4e5f60718293a4b5c6d7e8f02",
        "message": "sqlalchemy.exc.TimeoutError: QueuePool limit of size 25 overflow 0 reached, connection timed out, timeout 3.00",
        "stacktrace": (
            "Traceback (most recent call last):\n"
            "  File \"/app/checkout/orders.py\", line 142, in validate_cart_items\n"
            "    session = SessionLocal()  # leaked: never closed on item loop\n"
            "  File \"/app/checkout/db.py\", line 58, in get_connection\n"
            "    return engine.connect()\n"
            "sqlalchemy.exc.TimeoutError: QueuePool limit of size 25 overflow 0 reached, timeout 3.00"
        ),
    },
    {
        "timestamp": "2026-05-14T14:23:09.781Z",
        "level": "ERROR",
        "service": "checkout-service",
        "component": "order-validator",
        "pod": "checkout-service-7d9f8c-03",
        "trace_id": "a1b2c3d4e5f60718293a4b5c6d7e8f03",
        "message": "sqlalchemy.exc.TimeoutError: QueuePool limit of size 25 overflow 0 reached, connection timed out, timeout 3.00",
        "stacktrace": (
            "Traceback (most recent call last):\n"
            "  File \"/app/checkout/orders.py\", line 142, in validate_cart_items\n"
            "    session = SessionLocal()  # leaked: never closed on item loop\n"
            "  File \"/app/checkout/db.py\", line 58, in get_connection\n"
            "    return engine.connect()\n"
            "sqlalchemy.exc.TimeoutError: QueuePool limit of size 25 overflow 0 reached, timeout 3.00"
        ),
    },
    {
        "timestamp": "2026-05-14T14:24:31.209Z",
        "level": "ERROR",
        "service": "checkout-service",
        "component": "order-validator",
        "pod": "checkout-service-7d9f8c-01",
        "trace_id": "a1b2c3d4e5f60718293a4b5c6d7e8f04",
        "message": "sqlalchemy.exc.TimeoutError: QueuePool limit of size 25 overflow 0 reached, connection timed out, timeout 3.00",
        "stacktrace": (
            "Traceback (most recent call last):\n"
            "  File \"/app/checkout/orders.py\", line 142, in validate_cart_items\n"
            "    session = SessionLocal()  # leaked: never closed on item loop\n"
            "  File \"/app/checkout/db.py\", line 58, in get_connection\n"
            "    return engine.connect()\n"
            "sqlalchemy.exc.TimeoutError: QueuePool limit of size 25 overflow 0 reached, timeout 3.00"
        ),
    },
    {
        "timestamp": "2026-05-14T14:25:55.903Z",
        "level": "ERROR",
        "service": "checkout-service",
        "component": "http-server",
        "pod": "checkout-service-7d9f8c-04",
        "trace_id": "a1b2c3d4e5f60718293a4b5c6d7e8f05",
        "message": "POST /v1/checkout/submit -> 503 Service Unavailable (db_pool_exhausted, active=100/100, waiting=47)",
    },
    {
        "timestamp": "2026-05-14T14:27:12.334Z",
        "level": "WARN",
        "service": "checkout-service",
        "component": "db-pool",
        "pod": "checkout-service-7d9f8c-02",
        "trace_id": "a1b2c3d4e5f60718293a4b5c6d7e8f06",
        "message": "Detected 24 idle-in-transaction connections older than 120s from app_version=v2.14.0 (commit a7f3c91)",
    },
]

_PAYMENTS_SIGNAL_LOGS: list[dict[str, Any]] = [
    {
        "timestamp": "2026-05-14T14:20:11.019Z",
        "level": "WARN",
        "service": "payments-api",
        "component": "event-loop-monitor",
        "pod": "payments-api-7d9f8c-01",
        "trace_id": "b1b2c3d4e5f60718293a4b5c6d7e8f01",
        "message": "Event loop blocked for 4280ms during POST /v1/payments/authorize",
    },
    {
        "timestamp": "2026-05-14T14:21:44.512Z",
        "level": "ERROR",
        "service": "payments-api",
        "component": "card-validator",
        "pod": "payments-api-7d9f8c-02",
        "trace_id": "b1b2c3d4e5f60718293a4b5c6d7e8f02",
        "message": "Request timeout (504) while validating cardholder_name='Jean-Luc Picard-Riker III' in regex_match",
        "stacktrace": (
            "Traceback (most recent call last):\n"
            "  File \"/app/payments/validators.py\", line 47, in validate_cardholder_name\n"
            "    if not CARDHOLDER_RE.match(name):  # ^([a-zA-Z]+(\\s[a-zA-Z]+)*)+$\n"
            "TimeoutError: Worker killed by gunicorn SIGABRT after 10.0s CPU stall"
        ),
    },
    {
        "timestamp": "2026-05-14T14:22:58.887Z",
        "level": "ERROR",
        "service": "payments-api",
        "component": "card-validator",
        "pod": "payments-api-7d9f8c-03",
        "trace_id": "b1b2c3d4e5f60718293a4b5c6d7e8f03",
        "message": "Request timeout (504) while validating cardholder_name='Maria-Elena Santos-Cruz' in regex_match",
        "stacktrace": (
            "Traceback (most recent call last):\n"
            "  File \"/app/payments/validators.py\", line 47, in validate_cardholder_name\n"
            "    if not CARDHOLDER_RE.match(name):  # ^([a-zA-Z]+(\\s[a-zA-Z]+)*)+$\n"
            "TimeoutError: Worker killed by gunicorn SIGABRT after 10.0s CPU stall"
        ),
    },
    {
        "timestamp": "2026-05-14T14:24:15.102Z",
        "level": "ERROR",
        "service": "payments-api",
        "component": "card-validator",
        "pod": "payments-api-7d9f8c-04",
        "trace_id": "b1b2c3d4e5f60718293a4b5c6d7e8f04",
        "message": "Request timeout (504) while validating cardholder_name='Anne-Marie O'Connor-Smith' in regex_match",
        "stacktrace": (
            "Traceback (most recent call last):\n"
            "  File \"/app/payments/validators.py\", line 47, in validate_cardholder_name\n"
            "    if not CARDHOLDER_RE.match(name):  # ^([a-zA-Z]+(\\s[a-zA-Z]+)*)+$\n"
            "TimeoutError: Worker killed by gunicorn SIGABRT after 10.0s CPU stall"
        ),
    },
    {
        "timestamp": "2026-05-14T14:26:03.640Z",
        "level": "WARN",
        "service": "payments-api",
        "component": "autoscaler",
        "pod": "payments-api-7d9f8c-01",
        "trace_id": "b1b2c3d4e5f60718293a4b5c6d7e8f05",
        "message": "CPU saturation 99.2% across 8/8 replicas since release v3.8.2 (commit e4b29d0); HPA at maxReplicas",
    },
]

_CATALOG_SIGNAL_LOGS: list[dict[str, Any]] = [
    {
        "timestamp": "2026-05-14T14:20:00.104Z",
        "level": "WARN",
        "service": "catalog-service",
        "component": "redis-cache",
        "pod": "catalog-service-7d9f8c-01",
        "trace_id": "c1b2c3d4e5f60718293a4b5c6d7e8f01",
        "message": "Synchronized TTL expiry detected: 1,420 hot SKU keys expired within 200ms window (ttl=300s, jitter=0s)",
    },
    {
        "timestamp": "2026-05-14T14:20:01.412Z",
        "level": "ERROR",
        "service": "catalog-service",
        "component": "origin-db",
        "pod": "catalog-service-7d9f8c-02",
        "trace_id": "c1b2c3d4e5f60718293a4b5c6d7e8f02",
        "message": "Origin read-replica overload: 312 concurrent identical queries for sku='SKU-HOT-9912' (singleflight=disabled)",
        "stacktrace": (
            "Traceback (most recent call last):\n"
            "  File \"/app/catalog/cache.py\", line 89, in get_product_bundle\n"
            "    val = await fetch_from_origin(sku)  # singleflight lock removed in 91d8e2a\n"
            "  File \"/app/catalog/origin.py\", line 34, in fetch_from_origin\n"
            "    return await db.fetch_one(QUERY_PRODUCT, sku)\n"
            "asyncpg.exceptions.QueryCanceledError: canceling statement due to statement timeout (3000ms)"
        ),
    },
    {
        "timestamp": "2026-05-14T14:25:00.219Z",
        "level": "ERROR",
        "service": "catalog-service",
        "component": "origin-db",
        "pod": "catalog-service-7d9f8c-03",
        "trace_id": "c1b2c3d4e5f60718293a4b5c6d7e8f03",
        "message": "Origin read-replica overload: 289 concurrent identical queries for sku='SKU-HOT-9912' (singleflight=disabled)",
        "stacktrace": (
            "Traceback (most recent call last):\n"
            "  File \"/app/catalog/cache.py\", line 89, in get_product_bundle\n"
            "    val = await fetch_from_origin(sku)  # singleflight lock removed in 91d8e2a\n"
            "  File \"/app/catalog/origin.py\", line 34, in fetch_from_origin\n"
            "    return await db.fetch_one(QUERY_PRODUCT, sku)\n"
            "asyncpg.exceptions.QueryCanceledError: canceling statement due to statement timeout (3000ms)"
        ),
    },
    {
        "timestamp": "2026-05-14T14:25:02.874Z",
        "level": "WARN",
        "service": "catalog-service",
        "component": "redis-cache",
        "pod": "catalog-service-7d9f8c-04",
        "trace_id": "c1b2c3d4e5f60718293a4b5c6d7e8f04",
        "message": "Cache hit rate collapsed to 21.8% (baseline 96.4%); stampede wave repeating every 300s since v1.22.0 (commit 91d8e2a)",
    },
]


def get_service_logs_fixture(service: str) -> list[dict[str, Any]]:
    """Return 420+ deterministic log entries (signal + noisy DEBUG/INFO) for a service."""
    canonical = SERVICE_TO_CANONICAL.get(service.lower().strip(), service.lower().strip())
    if canonical == "checkout-svc":
        signal = _CHECKOUT_SIGNAL_LOGS
        svc_name = "checkout-service"
    elif canonical == "payments-svc":
        signal = _PAYMENTS_SIGNAL_LOGS
        svc_name = "payments-api"
    elif canonical == "catalog-svc":
        signal = _CATALOG_SIGNAL_LOGS
        svc_name = "catalog-service"
    else:
        return []

    noisy = _generate_noisy_logs(svc_name, count=415)
    combined = noisy + signal
    combined.sort(key=lambda entry: entry["timestamp"])
    return combined


METRICS_FIXTURES: dict[str, dict[str, Any]] = {
    "checkout-svc": {
        "service": "checkout-service",
        "window_min": 15,
        "timestamps": ["14:15", "14:18", "14:21", "14:24", "14:27", "14:30"],
        "metrics": {
            "p99_latency_ms": [185, 210, 1450, 3920, 4610, 4820],
            "error_rate_pct": [0.1, 0.2, 4.8, 12.1, 16.9, 18.4],
            "db_connections_active": [22, 28, 74, 98, 100, 100],
            "db_connections_max": [100, 100, 100, 100, 100, 100],
            "cpu_utilization_pct": [34.0, 36.2, 41.5, 44.1, 45.0, 44.8],
            "cache_hit_rate_pct": [94.2, 94.0, 93.8, 94.1, 93.9, 94.0],
        },
        "anomalies": [
            "db_connections_active saturated at 100/100 starting 14:24",
            "p99_latency_ms jumped 26x (185ms -> 4820ms)",
            "error_rate_pct rose from 0.1% to 18.4% (HTTP 503)",
        ],
    },
    "payments-svc": {
        "service": "payments-api",
        "window_min": 15,
        "timestamps": ["14:15", "14:18", "14:21", "14:24", "14:27", "14:30"],
        "metrics": {
            "p99_latency_ms": [120, 135, 3800, 7900, 9120, 9450],
            "error_rate_pct": [0.05, 0.08, 3.4, 8.9, 11.8, 12.7],
            "db_connections_active": [14, 15, 16, 15, 14, 15],
            "db_connections_max": [100, 100, 100, 100, 100, 100],
            "cpu_utilization_pct": [28.4, 31.0, 86.5, 97.8, 99.0, 99.2],
            "cache_hit_rate_pct": [98.1, 98.0, 97.9, 98.2, 98.0, 98.1],
        },
        "anomalies": [
            "cpu_utilization_pct spiked from 28.4% to 99.2% at 14:21",
            "p99_latency_ms jumped 78x (120ms -> 9450ms)",
            "db_connections_active remains normal (15/100), ruling out DB bottleneck",
        ],
    },
    "catalog-svc": {
        "service": "catalog-service",
        "window_min": 15,
        "timestamps": ["14:15", "14:18", "14:21", "14:24", "14:27", "14:30"],
        "metrics": {
            "p99_latency_ms": [95, 102, 2890, 410, 3150, 520],
            "error_rate_pct": [0.02, 0.03, 5.4, 0.8, 6.1, 1.1],
            "db_connections_active": [18, 19, 91, 32, 95, 38],
            "db_connections_max": [100, 100, 100, 100, 100, 100],
            "cpu_utilization_pct": [25.0, 26.1, 88.4, 35.0, 94.0, 41.2],
            "cache_hit_rate_pct": [96.4, 96.2, 24.5, 89.1, 21.8, 86.0],
        },
        "anomalies": [
            "cache_hit_rate_pct collapses periodically every 5 minutes (96.4% -> 21.8%)",
            "db_connections_active and origin CPU spike in lockstep with cache misses",
            "Sawtooth latency pattern (95ms -> 3150ms) indicates synchronized TTL stampede",
        ],
    },
}


DEPLOYS_FIXTURES: dict[str, list[dict[str, Any]]] = {
    "checkout-svc": [
        {
            "deploy_id": "dep-chk-20260514-02",
            "service_id": "checkout-svc",
            "version": "v2.14.0",
            "commit_sha": "a7f3c91",
            "author": "m.chen@acme.io",
            "timestamp": "2026-05-14T14:18:00Z",
            "pr_number": 4812,
            "status": "active",
            "summary": "Refactor order validation to open per-item DB session for promo checks",
            "diff_snippet": (
                "- with SessionLocal() as session:\n"
                "+ for item in cart.items:\n"
                "+     session = SessionLocal()  # BUG: missing context manager / session.close()"
            ),
            "rollback_cmd": "kubectl rollout undo deployment/checkout-service -n prod --to-revision=41",
        },
        {
            "deploy_id": "dep-chk-20260513-01",
            "service_id": "checkout-svc",
            "version": "v2.13.9",
            "commit_sha": "3c91e04",
            "author": "s.patel@acme.io",
            "timestamp": "2026-05-13T19:40:00Z",
            "pr_number": 4799,
            "status": "previous_stable",
            "summary": "Add structured telemetry tags for Apple Pay checkout funnel",
            "diff_snippet": "+ span.set_tag('payment.method', 'apple_pay')",
            "rollback_cmd": "N/A (previous stable)",
        },
    ],
    "payments-svc": [
        {
            "deploy_id": "dep-pay-20260514-01",
            "service_id": "payments-svc",
            "version": "v3.8.2",
            "commit_sha": "e4b29d0",
            "author": "d.kim@acme.io",
            "timestamp": "2026-05-14T14:19:30Z",
            "pr_number": 2194,
            "status": "active",
            "summary": "Add strict cardholder name validation regex before processor submission",
            "diff_snippet": (
                "+ CARDHOLDER_RE = re.compile(r'^([a-zA-Z]+(\\s[a-zA-Z]+)*)+$')  # BUG: nested quantifier ReDoS"
            ),
            "rollback_cmd": "kubectl rollout undo deployment/payments-api -n prod --to-revision=88",
        },
        {
            "deploy_id": "dep-pay-20260512-03",
            "service_id": "payments-svc",
            "version": "v3.8.1",
            "commit_sha": "8a10f22",
            "author": "r.garcia@acme.io",
            "timestamp": "2026-05-12T16:05:00Z",
            "pr_number": 2180,
            "status": "previous_stable",
            "summary": "Bump Stripe SDK timeout from 5s to 8s for 3DS2 challenges",
            "diff_snippet": "- STRIPE_TIMEOUT = 5.0\n+ STRIPE_TIMEOUT = 8.0",
            "rollback_cmd": "N/A (previous stable)",
        },
    ],
    "catalog-svc": [
        {
            "deploy_id": "dep-cat-20260514-01",
            "service_id": "catalog-svc",
            "version": "v1.22.0",
            "commit_sha": "91d8e2a",
            "author": "a.novak@acme.io",
            "timestamp": "2026-05-14T14:14:00Z",
            "pr_number": 1640,
            "status": "active",
            "summary": "Standardize Redis TTLs for product catalog to 300s and simplify cache wrapper",
            "diff_snippet": (
                "- ttl = 300 + random.randint(0, 60)\n"
                "- return await singleflight.do(sku, lambda: fetch_from_origin(sku))\n"
                "+ ttl = 300  # BUG: removed TTL jitter and singleflight lock"
            ),
            "rollback_cmd": "kubectl rollout undo deployment/catalog-service -n prod --to-revision=29",
        },
        {
            "deploy_id": "dep-cat-20260511-02",
            "service_id": "catalog-svc",
            "version": "v1.21.4",
            "commit_sha": "5f20b11",
            "author": "l.wright@acme.io",
            "timestamp": "2026-05-11T11:20:00Z",
            "pr_number": 1628,
            "status": "previous_stable",
            "summary": "Add pagination cursor support for category search",
            "diff_snippet": "+ query = query.limit(page_size).offset(cursor)",
            "rollback_cmd": "N/A (previous stable)",
        },
    ],
}


RUNBOOKS_FIXTURES: list[dict[str, Any]] = [
    {
        "id": "rb-db-pool-01",
        "title": "Database Connection Pool Exhaustion (PgBouncer / SQLAlchemy)",
        "service": "checkout-service",
        "tags": ["db", "pool", "exhaustion", "pgbouncer", "sqlalchemy", "503", "checkout", "timeout"],
        "symptoms": "HTTP 503 spikes, QueuePool TimeoutError, db_connections_active pinned at 100%, idle-in-transaction connections climbing.",
        "diagnosis_steps": [
            "Check recent deploys for unclosed DB sessions or missing context managers.",
            "Verify pg_stat_activity for idle-in-transaction sessions.",
            "Confirm if p99 latency spike correlates directly with deploy timestamp.",
        ],
        "mitigation_steps": [
            "Immediately rollback the offending deployment via `kubectl rollout undo`.",
            "Terminate orphaned idle-in-transaction sessions if pool does not recover within 60s.",
            "Follow up with a code fix wrapping sessions in `with SessionLocal() as session:` and adding a pool-leak regression test.",
        ],
        "escalation": "#inc-database-oncall (DBA) & #checkout-eng",
    },
    {
        "id": "rb-redos-cpu-02",
        "title": "CPU Saturation & Catastrophic Regex Backtracking (ReDoS)",
        "service": "payments-api",
        "tags": ["cpu", "regex", "redos", "backtracking", "504", "timeout", "payments", "event-loop"],
        "symptoms": "Pod CPU pegged at ~99-100%, event loop stalls, 504 Gateway Timeouts, normal DB connection counts.",
        "diagnosis_steps": [
            "Inspect recent deploys for newly introduced regular expressions with nested quantifiers.",
            "Check ERROR logs for worker SIGABRT / timeout stacktraces pointing to validation functions.",
            "Confirm DB and downstream latency are normal to isolate compute-bound stall.",
        ],
        "mitigation_steps": [
            "Immediately rollback the offending release to restore worker availability.",
            "Replace nested-quantifier regex with a linear-time pattern (e.g., `^[A-Za-zÀ-ÿ'\\-\\s]{1,100}$`) or RE2.",
            "Add adversarial input fuzzing tests (hyphenated/long strings) to CI.",
        ],
        "escalation": "#inc-payments-oncall & #security-appsec",
    },
    {
        "id": "rb-redis-stampede-03",
        "title": "Redis Cache Stampede & Thundering Herd Mitigation",
        "service": "catalog-service",
        "tags": ["redis", "cache", "stampede", "thundering-herd", "ttl", "jitter", "singleflight", "catalog"],
        "symptoms": "Periodic sawtooth latency spikes, sudden collapse in cache_hit_rate_pct, surge of identical queries hitting origin DB read replicas.",
        "diagnosis_steps": [
            "Check if cache misses occur on a fixed periodic interval (e.g., every 300s).",
            "Inspect recent deploys for changes to Redis TTL jitter or singleflight / mutex coalescing.",
            "Verify origin DB read-replica CPU and query cancellation logs.",
        ],
        "mitigation_steps": [
            "Rollback the cache configuration deploy to restore TTL jitter and singleflight request coalescing.",
            "Temporarily enable stale-while-revalidate or warm hot SKU keys if origin DB remains elevated.",
            "Ensure all cache writes include randomized TTL jitter (e.g., +10-20%) and per-key singleflight locks.",
        ],
        "escalation": "#inc-platform-cache & #catalog-eng",
    },
]
