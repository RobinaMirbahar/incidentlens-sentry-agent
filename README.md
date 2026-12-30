<div align="center">

![IncidentLens — A Visual Guide](assets/incidentlens_visual_guide_banner.jpg)

# IncidentLens

**Autonomous On-Call Incident Triage Agent & Sentry Agent Tracing Lab**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Sentry SDK](https://img.shields.io/badge/Sentry%20SDK-2.41%2B%20%7C%203.x-362D59?style=flat-square&logo=sentry&logoColor=white)](https://docs.sentry.io/platforms/python/agent-tracing/)
[![Tests](https://img.shields.io/badge/Tests-8%2F8%20Passing-22C55E?style=flat-square)](tests/test_incidentlens.py)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue?style=flat-square)](LICENSE)

[Read the DEV.to Deep Dive](https://dev.to/robinamirbahar/debugging-the-on-call-agent-how-sentry-agent-tracing-caught-a-99-token-explosion-and-silent-retry-1ig7) · [Quickstart](#quickstart) · [Architecture](#architecture--sentry-agent-tracing) · [Benchmarks](#verified-before-vs-after-results)

</div>

---

## Overview

**IncidentLens** is an autonomous on-call incident triage agent built to demonstrate how **Sentry Agent Tracing** uncovers silent, production-grade AI agent regressions that return HTTP `200 OK` with zero uncaught exceptions.

It ships with a reproducible **Buggy v1 vs. Optimized v2** toggle in both its Web UI and CLI across three realistic SEV-1/SEV-2 scenarios (*DB Connection Pool Exhaustion*, *Bad Deploy Regex Backtracking*, and *Redis Cache Stampede*), backed by four deterministic diagnostic tools:

1. `fetch_service_logs` (Buggy v1 dumps 420+ raw DEBUG/INFO lines; Optimized v2 filters to `ERROR`/`WARN` and deduplicates stacktraces)
2. `query_metrics` (latency, error rate, DB pool / CPU / cache saturation)
3. `get_recent_deploys` (Buggy v1 silently returns `{"deploys": []}` on `checkout-service` vs. `checkout-svc`; Optimized v2 normalizes IDs and returns valid-service hints)
4. `search_runbooks` (retrieves matching mitigation and rollback procedures)

---

## Verified Before vs. After Results

![Buggy v1 vs. Optimized v2 Metrics Infographic](assets/incidentlens_v1_vs_v2_infographic.jpg)

Measured on `db_pool_exhaustion` (`checkout-service`, SEV-1) in Sentry Trace `bc378b58508d43e9999659f8699de497` (`23` spans across `3` agent runs):

| Metric | Buggy v1 (Before) | Optimized v2 (After) | Delta |
| :--- | ---: | ---: | ---: |
| **End-to-End Latency** | `4.63s` | `835.83ms` | **-82.0%** |
| **Input Tokens** | `211,996` | `1,929` | **-99.1%** |
| **Total Tokens** | `212,493` | `2,211` | **-99.0%** |
| **Tool Calls** | `6` (sequential + 2 misses) | `4` (parallel batch) | **-33.3%** |
| **LLM Turns** | `7` turns | `2` turns | **-71.4%** |
| **Est. Cost per Triage** | `$0.032098` | `$0.000459` | **-98.6%** |

---

## Architecture & Sentry Agent Tracing

![IncidentLens Architecture and Sentry OTel Span Tree](assets/incidentlens_architecture_hd.jpg)

IncidentLens emits OpenTelemetry-aligned `gen_ai.*` spans using `sentry-sdk` (compatible with both `2.41+` and `3.x`):

- `gen_ai.invoke_agent`: Root agent span with `gen_ai.conversation.id` set via `sentry_sdk.set_conversation_id()`.
- `gen_ai.chat`: LLM call span closed **before** tool execution starts so tool I/O never inflates model latency.
- `gen_ai.execute_tool`: Sibling tool spans recording `gen_ai.tool.name`, arguments, and result payloads.

### Live Sentry & Dashboard Screenshots

| Sentry Explore -> Agents Overview | Buggy v1 Trace Waterfall (`4.63s`) |
| :---: | :---: |
| ![Sentry Agents Overview](assets/sentry_agents_overview.jpg) | ![Sentry Buggy Waterfall](assets/sentry_waterfall_clean.jpg) |

| Optimized v2 Trace Waterfall (`835.83ms`) | IncidentLens Web Dashboard |
| :---: | :---: |
| ![Sentry Fixed Waterfall](assets/sentry_waterfall_fixed.png) | ![IncidentLens Web UI](assets/incidentlens_dashboard.png) |

---

## Quickstart

### 1. Install Dependencies
```bash
git clone https://github.com/RobinaMirbahar/incidentlens-sentry-agent.git
cd incidentlens-sentry-agent
python -m venv .venv
# Windows: .venv\Scripts\activate  |  macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure `.env`
```bash
cp .env.example .env
```
Set `SENTRY_DSN` from your Sentry project, and choose your provider:
- `LLM_PROVIDER=gemini` with `GEMINI_API_KEY` (primary)
- `LLM_PROVIDER=openai` with `OPENAI_API_KEY` (optional fallback)
- `LLM_PROVIDER=demo` (zero-cost deterministic mode that exercises all 4 real tools and emits live Sentry `gen_ai.*` spans)

### 3. Run the Web UI or CLI
```bash
# Web Dashboard at http://127.0.0.1:8000
uvicorn app:app --reload

# One-command CLI comparison + follow-up turn (flushes spans to Sentry)
python run_cli.py --incident db_pool_exhaustion --mode both --followup
```

### 4. Run Tests
```bash
pytest -v tests/test_incidentlens.py
```

---

## Project Structure

```text
incidentlens-sentry-agent/
├── app.py                     # FastAPI server & REST endpoints
├── run_cli.py                 # CLI runner with side-by-side comparison & Sentry flush
├── incidentlens/
│   ├── agent.py               # Dual-LLM + demo agent loop (sequential vs. asyncio.gather)
│   ├── tracing.py             # Sentry SDK 2.x/3.x init & OTel gen_ai.* span helpers
│   ├── tools.py               # 4 diagnostic tools (Buggy v1 vs. Optimized v2)
│   └── fixtures.py            # 3 deterministic production incident datasets
├── static/index.html          # Dark-mode A/B observability dashboard
├── tests/test_incidentlens.py # Offline pytest suite (8/8 passing)
└── assets/                    # HD architecture visuals & live Sentry screenshots
```

## License

MIT License. See [LICENSE](LICENSE) for details.

---

⭐ Star this repo if you found it useful! 🐛 Found a bug? [Report it here](https://github.com/RobinaMirbahar/incidentlens-sentry-agent/issues) · 🍌 Check out the new Nano Banana project: [embroidery-samurai-nano-banana-veo](https://github.com/RobinaMirbahar/embroidery-samurai-nano-banana-veo)
