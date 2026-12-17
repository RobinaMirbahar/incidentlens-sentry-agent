---
title: "Debugging the On-Call Agent: How Sentry Agent Tracing Caught a 99% Token Explosion and Silent Retry Loop"
published: true
tags: devchallenge, sentrychallenge, ai, sentry
cover_image: https://raw.githubusercontent.com/RobinaMirbahar/incidentlens-sentry-agent/main/assets/incidentlens_visual_guide_banner.jpg
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

![A Visual Guide to IncidentLens and Sentry Agent Tracing](https://raw.githubusercontent.com/RobinaMirbahar/incidentlens-sentry-agent/main/assets/incidentlens_visual_guide_banner.jpg)

## What I Built

**IncidentLens** is an autonomous on-call incident triage agent built for SREs and backend engineers. When a production alert fires (*DB Connection Pool Exhaustion*, *Bad Deploy Regex Backtracking*, or *Redis Cache Stampede*), IncidentLens investigates the outage across four diagnostic tools (service logs, time-series metrics, deployment history, and incident runbooks) and produces a structured root-cause analysis, rollback plan, and Slack update.

To turn agent observability from theory into a reproducible lab, IncidentLens ships with a **Buggy v1 vs. Optimized v2** toggle in both its Web UI and CLI:
- **Stack:** Python 3.12, FastAPI, Uvicorn, Pydantic v2, Google Gemini (`google-genai`, with OpenAI fallback and a deterministic `demo` mode for zero-cost trace reproduction).
- **Instrumentation:** Official Python **`sentry-sdk` (`3.1.0`, compatible with `>= 2.41.0`)** emitting OpenTelemetry-aligned `gen_ai.*` spans (`gen_ai.invoke_agent`, `gen_ai.chat`, `gen_ai.execute_tool`) and multi-turn `gen_ai.conversation.id` tracking.

Every single bug in **Buggy v1** returns HTTP `200 OK` with zero uncaught exceptions. Traditional error monitoring sees a completely "healthy" system while latency, token usage, and cost quietly spiral out of control. **Sentry Agent Tracing** catches all three in seconds.

## Demo

Reproduce the exact Buggy v1 vs. Optimized v2 traces locally in one command:
```bash
# Interactive A/B Web Dashboard (http://127.0.0.1:8000)
uvicorn app:app --reload

# One-command CLI comparison + follow-up turn (flushes all spans to Sentry)
python run_cli.py --incident db_pool_exhaustion --mode both --followup
```

![IncidentLens Web Dashboard: Buggy v1 vs. Optimized v2](https://raw.githubusercontent.com/RobinaMirbahar/incidentlens-sentry-agent/main/assets/incidentlens_dashboard.png)

## Code

Public GitHub Repository: [RobinaMirbahar/incidentlens-sentry-agent](https://github.com/RobinaMirbahar/incidentlens-sentry-agent)

| Module | Responsibility |
| --- | --- |
| `incidentlens/tracing.py` | Sentry SDK 2.x/3.x initialization (`data_collection`, `GoogleGenAIIntegration`), OTel `gen_ai.*` span helpers, `set_conversation_id()`, and `flush_sentry()`. |
| `incidentlens/agent.py` | Multi-turn tool-calling loop with sequential (Buggy v1) vs. `asyncio.gather` parallel (Optimized v2) execution + follow-up conversation support. |
| `incidentlens/tools.py` | 4 deterministic diagnostic tools (`fetch_service_logs`, `query_metrics`, `get_recent_deploys`, `search_runbooks`) with Buggy v1 vs. Optimized v2 behavior. |
| `incidentlens/fixtures.py` | Realistic production telemetry fixtures for 3 SEV-1/SEV-2 incidents (including 420+ raw JSON log lines for the token-bloat scenario). |
| `app.py` & `static/index.html` | FastAPI backend + dark-mode A/B dashboard with live KPI cards, tool timeline, follow-up button, and Sentry Trace ID badge. |

## How I Traced My Agent with Sentry

![IncidentLens Architecture and Sentry OTel Span Tree](https://raw.githubusercontent.com/RobinaMirbahar/incidentlens-sentry-agent/main/assets/incidentlens_architecture_hd.jpg)

I instrumented IncidentLens with the official Python **`sentry-sdk`** using a clean, sibling-nested OpenTelemetry GenAI span hierarchy:

```text
invoke_agent incidentlens-triage-fixed  (op: "gen_ai.invoke_agent", gen_ai.conversation.id)
├── chat gemini-2.5-flash               (op: "gen_ai.chat", gen_ai.usage.input_tokens / output_tokens)
├── execute_tool fetch_service_logs     (op: "gen_ai.execute_tool", gen_ai.tool.name, arguments, result)
├── execute_tool query_metrics          (op: "gen_ai.execute_tool")
├── execute_tool get_recent_deploys     (op: "gen_ai.execute_tool")
├── execute_tool search_runbooks        (op: "gen_ai.execute_tool")
└── chat gemini-2.5-flash               (op: "gen_ai.chat")
```

### Key Instrumentation Decisions & Real SDK Gotchas

1. **Closing `gen_ai.chat` *before* `gen_ai.execute_tool` starts:**
   Both `gen_ai.chat` and `gen_ai.execute_tool` are created as **siblings** under `gen_ai.invoke_agent`, never nested inside each other. If you nest tool execution inside the LLM span, Sentry's Model Latency charts get polluted by tool I/O time.

2. **Handling `sentry-sdk 3.x` API changes cleanly (`incidentlens/tracing.py`):**
   While testing live ingestion on `sentry-sdk==3.1.0`, I hit two real breaking changes compared to `2.x`: `send_default_pii` was replaced by `data_collection`, and `Span.set_data` / `start_transaction` moved to `Span.set_attribute` / `start_span(attributes={"sentry.op": ...})`. I wrote a thin compatibility wrapper so IncidentLens works seamlessly on both `2.x` and `3.x`:

```python
base_kwargs = {
    "dsn": dsn,
    "environment": os.getenv("SENTRY_ENVIRONMENT", "development"),
    "traces_sample_rate": 1.0,
    "integrations": integrations,
}

# sentry-sdk 3.x uses data_collection; 2.x uses send_default_pii
try:
    sentry_sdk.init(
        **base_kwargs,
        data_collection={"gen_ai": {"inputs": True, "outputs": True}},
    )
except TypeError:
    sentry_sdk.init(**base_kwargs, send_default_pii=True)
```

3. **Explicit `sentry_sdk.flush(timeout=10)` for CLI runs:**
   Short-lived CLI scripts can exit before Sentry's background transport flushes queued spans. Calling `sentry_sdk.flush(timeout=10)` at the end of `run_cli.py` guarantees every `gen_ai.*` span lands in Sentry.

### Where Everything Appears in Sentry
- **Explore -> Agents (Overview):** Agent runs (`3`), estimated cost (`$0.00858`), LLM call counts (`10`), total tokens (`215,343`), and tool call distribution (`get_recent_deploys: 4` vs. `2` for every other tool).
- **Explore -> Traces (Trace Waterfall):** End-to-end span waterfall (`23` spans in trace `bc378b58508d43e9999659f8699de497`) exposing the exact sequential staircase vs. parallel batching and per-turn token counts.
- **Conversations Grouping:** Every run sets `gen_ai.conversation.id` via `sentry_sdk.set_conversation_id()`, linking the initial triage (`835.83ms`) and the follow-up Slack/rollback turn (`264.17ms`) into one session (`inc-db_pool_exhaustion-aa5bd04f`).

## What the Traces Showed

### 1. Performance (Before vs. After in Sentry Trace `bc378b58508d43e9999659f8699de497`)

![IncidentLens Buggy v1 vs. Optimized v2 Metrics Infographic](https://raw.githubusercontent.com/RobinaMirbahar/incidentlens-sentry-agent/main/assets/incidentlens_v1_vs_v2_infographic.jpg)

Measured on the `db_pool_exhaustion` (`checkout-service`, SEV-1) incident in Sentry (`23` spans across `3` agent runs, `215,343` total tokens):

| Metric | Buggy v1 (Before) | Optimized v2 (After) | Delta |
| --- | ---: | ---: | ---: |
| **End-to-End Latency** | `4.63s` (`4,636.5 ms`) | `835.83ms` | **-82.0% faster** |
| **Input Tokens** | `211,996` | `1,929` | **-99.1% reduction** |
| **Total Tokens (in + out)** | `212,493` (`212K`) | `2,211` (`2.2K`) | **-99.0% reduction** |
| **Tool Calls** | `6` (sequential + 2 silent misses) | `4` (parallel batch) | **-33.3% fewer calls** |
| **LLM Turns** | `7` turns | `2` turns | **-71.4% fewer turns** |
| **Est. Cost per Triage** | `$0.032098` | `$0.000459` | **-98.6% cheaper** |

- **Buggy v1 Conversation ID:** `inc-db_pool_exhaustion-043e5ed9` (`13` sequential child spans)
- **Optimized v2 + Follow-up Conversation ID:** `inc-db_pool_exhaustion-aa5bd04f` (triage: `835.83ms`, `2.2K` tokens + follow-up Slack/rollback turn: `264.17ms`, `639` tokens)

### 2. What Went Wrong (Span-by-Span Forensics)

Traditional application logs showed **zero errors** (`Issues: 0` in Sentry). Opening trace `bc378b58508d43e9999659f8699de497` in Sentry's waterfall immediately exposed **three compounding failure modes**:

#### Bug #1: The 99% Context / Token Explosion ("The Log Dump")
Looking at the per-turn token counts on `gen_ai.chat` spans in `invoke_agent incidentlens-triage-buggy`:
- **Turn 1 (`gen_ai.chat`):** `403` tokens (`358` in + `45` out) -> calls `fetch_service_logs(service="checkout-service", level="ALL")`
- **Turn 2 (`gen_ai.chat`):** **`34,996` tokens** (an **86x jump** in a single turn!)
- **Turns 3-7 (`gen_ai.chat`):** `35,157` -> `35,173` -> `35,187` -> `35,444` -> `36,133` tokens

Because `fetch_service_logs` dumped **420+ raw JSON log lines** (mostly `DEBUG`/`INFO` healthchecks) into the conversation history, the agent re-sent that entire 34K-token log dump on **every single subsequent turn**, burning `211,996` input tokens for one triage.

#### Bug #2: The Silent Tool-Call Retry Loop ("Canonical ID Mismatch")
In **Explore -> Agents -> Tool Calls**, `get_recent_deploys` had **`4` calls** while every other tool had `2`. Inspecting the waterfall revealed three consecutive calls in Buggy v1:
1. `get_recent_deploys(service_id="checkout-service")` -> `361.17ms` -> `{"deploys": [], "status": "ok"}`
2. `get_recent_deploys(service_id="checkout")` -> `358.28ms` -> `{"deploys": [], "status": "ok"}`
3. `get_recent_deploys(service_id="checkout-svc")` -> `357.36ms` -> hit!

Because the deploy registry keyed on `checkout-svc` and returned a `200 OK` empty list instead of an error or hint, the agent silently burned **2 extra LLM turns + ~70,000 extra input tokens** guessing the service name.

#### Bug #3: The Serial Tool-Call Staircase
In Buggy v1, each diagnostic tool was called one per LLM turn (`fetch_service_logs` -> LLM -> `query_metrics` -> LLM -> `get_recent_deploys` x 3 -> LLM -> `search_runbooks` -> LLM), creating a 13-span staircase totaling **`4.63s`**.

### 3. How I Fixed It

1. **Filter & Deduplicate Logs (`incidentlens/tools.py`):**
   In Optimized v2, `fetch_service_logs` filters to `ERROR`/`WARN`, deduplicates repeated stacktraces, and returns a compact structured summary, dropping Turn 2 context from `34,996` tokens to `1,798` tokens (**-99.1% input tokens**).

2. **Normalize Service IDs + Return Hints (`incidentlens/tools.py`):**
   `get_recent_deploys` normalizes `-service` / `-api` suffixes to `-svc` automatically and returns `valid_service_ids` hints on a miss, eliminating the silent retry loop completely (`1` call instead of `3`).

3. **Parallel Tool Batching (`incidentlens/agent.py`):**
   Updated the system prompt to batch all 4 independent read-only diagnostic tools in Turn 1 and executed them concurrently with `asyncio.gather`:
   ```python
   results = await asyncio.gather(
       *[_execute_traced_tool(1, tname, targs, mode) for tname, targs in batch]
   )
   ```
   All 4 tools now execute concurrently in `~365ms` wall-clock time, collapsing the entire triage from `4.63s` (7 turns) to **`835.83ms` (2 turns)**.

## Traces and Screenshots

### 1. Sentry Explore -> Agents Overview (`$0.00858` Est. Cost, `3` Agent Runs, `get_recent_deploys: 4`)
![Sentry Explore Agents Overview](https://raw.githubusercontent.com/RobinaMirbahar/incidentlens-sentry-agent/main/assets/sentry_agents_overview.jpg)

### 2. Buggy v1 Trace Waterfall (`4.63s`, 13 Sequential Spans, Silent Retry Loop)
![Sentry Buggy v1 Trace Waterfall](https://raw.githubusercontent.com/RobinaMirbahar/incidentlens-sentry-agent/main/assets/sentry_waterfall_clean.jpg)

### 3. Optimized v2 Trace Waterfall (`835.83ms`, 4 Parallel Tool Spans in Turn 1)
![Sentry Optimized v2 Trace Waterfall](https://raw.githubusercontent.com/RobinaMirbahar/incidentlens-sentry-agent/main/assets/sentry_waterfall_fixed.png)

### 4. IncidentLens Web UI (Side-by-Side Buggy v1 vs. Optimized v2 Comparison)
![IncidentLens Web UI](https://raw.githubusercontent.com/RobinaMirbahar/incidentlens-sentry-agent/main/assets/incidentlens_dashboard.png)

## Bonus

IncidentLens demonstrates all three bonus observability patterns in Sentry:
- **Conversations View:** Clicking **"Draft Slack Update + Rollback Steps"** in the UI (or passing `--followup` in the CLI) runs a second agent turn (`264.17ms`, `639` tokens) reusing `gen_ai.conversation.id = inc-db_pool_exhaustion-aa5bd04f`, grouping the full multi-turn incident workflow in Sentry.
- **Catching Broken / Silent Tool Calls:** Exposes the `get_recent_deploys` `200 OK` empty-result retry loop (`4` calls in **Explore -> Agents -> Tool Calls**) that traditional error monitoring completely misses (`Issues: 0`).
- **Eliminating Wasted Tokens:** Pinpoints the exact `403 -> 34,996` token spike on Turn 2 and eliminates **99.1%** of wasted input tokens (`211,996` -> `1,929`).
