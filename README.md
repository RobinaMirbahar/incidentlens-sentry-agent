# IncidentLens — Autonomous On-Call Incident Triage Agent

**Who debugs the on-call AI agent?**

IncidentLens is a multi-step AI incident triage agent built for the **DEV.to Sentry Agent Tracing Challenge**. It investigates production alerts across logs, metrics, recent deploys, and runbooks—and ships with a reproducible **Buggy v1 vs. Optimized v2** toggle so you can see 3 realistic agent failure modes directly in **Sentry AI Agents Monitoring**:

1. **Context / Token Explosion ("The Log Dump")** — `fetch_service_logs` dumps 420+ unfiltered `DEBUG`/`INFO` healthcheck lines, ballooning input tokens ~10x.
2. **Silent Tool-Call Retry Loop ("The Canonical ID Mismatch")** — Alerts reference `checkout-service`, while `get_recent_deploys` keys on `checkout-svc` and silently returns `{"deploys": [], "status": "ok"}`, causing the agent to loop guessing service names.
3. **Serial Tool-Call Waterfall ("One-by-One Triage")** — Sequential single-tool turns create a staircase latency waterfall instead of batching independent diagnostic tools in parallel via `asyncio.gather`.

---

## Quickstart

### 1. Install Dependencies

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

*(Or with `uv`: `uv venv .venv && uv pip install --python .venv/Scripts/python.exe -r requirements.txt`)*

### 2. Configure `.env`

Copy `.env.example` to `.env` and add your **Gemini API key** (primary LLM provider) and **Sentry DSN**:

```bash
cp .env.example .env
```

```env
# Sentry Agent Tracing (free Developer plan includes Agent Tracing)
SENTRY_DSN=https://<your-key>@o<org>.ingest.us.sentry.io/<project>
SENTRY_ENVIRONMENT=development

# Primary LLM Provider: Google Gemini (recommended)
LLM_PROVIDER=auto
GEMINI_API_KEY=your-gemini-api-key
GEMINI_MODEL=gemini-2.5-flash

# Optional Fallback: OpenAI
# OPENAI_API_KEY=sk-...
# OPENAI_MODEL=gpt-4o-mini
```

### 3. Run via Web UI (1 Command)

```bash
uvicorn app:app --reload
```

Open **http://127.0.0.1:8000** in your browser:
- Pick any of the 3 production incidents (`db_pool_exhaustion`, `bad_deploy_regex`, `redis_cache_stampede`).
- Run **Buggy v1**, then switch to **Optimized v2** to see the side-by-side latency, token, tool-call, and cost comparison.
- Click **"Draft Slack Update + Rollback Steps"** to run a follow-up turn sharing the same `gen_ai.conversation.id` for Sentry's **Conversations** view.

### 4. Run via CLI (1 Command)

```bash
# Run Buggy v1, Optimized v2, side-by-side comparison, and a follow-up turn:
python run_cli.py --incident db_pool_exhaustion --mode both --followup
```

*(CLI automatically calls `sentry_sdk.flush(timeout=10)` before exiting so all spans arrive in Sentry.)*

### 5. Run Tests

```bash
pytest -v
```

---

## Viewing Traces in Sentry

Once you run a triage with `SENTRY_DSN` configured, open your Sentry project and navigate to **Explore → Agents** (or **Dashboards → AI Agents**):

| Sentry View | What to Look For in IncidentLens |
| --- | --- |
| **AI Agents → Overview** | Total Agent Runs, LLM Calls, Avg/P95 Duration, Tokens Used, and clickable Traces Table comparing Buggy v1 vs. Optimized v2. |
| **AI Agents → Models** | Per-model (`gemini-2.5-flash`) request counts, Avg/P95 latency, est. cost, and input/output token breakdown showing the ~90% token drop. |
| **AI Agents → Tools** | Invocation volume and duration per `gen_ai.tool.name` (`fetch_service_logs`, `query_metrics`, `get_recent_deploys`, `search_runbooks`) exposing the `get_recent_deploys` retry loop. |
| **Explore → Traces (AI Spans)** | Full OTel-aligned waterfall (`gen_ai.invoke_agent` → sibling `gen_ai.chat` + `gen_ai.execute_tool` spans) contrasting the Buggy v1 sequential staircase against the Optimized v2 parallel batch. |
| **AI Agents → Conversations** | Multi-turn thread grouped by `gen_ai.conversation.id` linking the initial incident triage with the follow-up Slack/rollback turn. |

---

## Project Structure

```text
├── app.py                     # FastAPI server + REST endpoints
├── run_cli.py                 # 1-command CLI runner with Sentry flush
├── static/index.html          # Dark-mode single-page dashboard (Tailwind CDN)
├── incidentlens/
│   ├── fixtures.py            # 3 deterministic production incident datasets
│   ├── tools.py               # 4 diagnostic tools (buggy vs fixed modes)
│   ├── tracing.py             # Sentry SDK (>=2.41.0) & OTel gen_ai.* span helpers
│   └── agent.py               # Gemini-first (& OpenAI fallback) triage agent loop
├── tests/test_incidentlens.py # Offline pytest suite (no live API keys required)
├── README.md
└── DEV_POST_DRAFT.md          # Ready-to-publish DEV.to challenge submission draft
```
