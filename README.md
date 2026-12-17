# Incident Response & Runbook Memory Agent

Built for **HackwithHyderabad 4.0**, the **Incident Response & Runbook Memory Agent** is an SRE triage and runbook assistant powered by **Hindsight** persistent memory (`retain`, `recall`, `reflect`) and any **OpenAI-compatible LLM** (defaulting to `gemini-3.5-flash-lite` with automatic failover to `qwen/qwen3-32b`).

Stateless incident assistants give generic advice on every outage and forget what failed last time. This agent remembers past production incidents, surfaces **failed remediation attempts to avoid repeating**, and learns immediately from every resolved incident—showing a live **Before (Stateless) vs. After (Hindsight)** comparison on every triage.

---

## How Hindsight Persistent Memory Powers the Agent

```text
Incoming Incident (Service, Severity, Deploy Tag, Error Logs)
   │
   ├──► Hindsight `arecall`  (TEMPR multi-strategy retrieval: semantic + entity + temporal facts)
   ├──► Hindsight `areflect` (Server-side synthesis over bank memories & past failed attempts)
   │
   ▼
OpenAI-Compatible LLM (Primary ─► Automatic Failover ─► Deterministic Safe Fallback)
   ├──► BEFORE (Stateless Baseline): diagnosis using only raw logs, zero history
   └──► AFTER  (Hindsight-Enriched): ranked root causes, exact runbook steps, & pitfalls to avoid
   │
   ▼
Engineer Resolves Incident
   └──► Hindsight `aretain` (persists root cause, failed fixes, & post-mortem to `HINDSIGHT_BANK_ID`)
```

1. **Before vs. After Triage Comparison**: Every triage runs a stateless baseline alongside a Hindsight-enriched diagnosis (`recall` + `reflect`), quantifying the specificity gain and listing concrete differences.
2. **Pitfalls-to-Avoid Warnings**: Historical failed fixes (e.g., pod restarts triggering a PgBouncer thundering herd, or scaling workers worsening Stripe `429` storms) are extracted from Hindsight and highlighted before engineers act.
3. **Post-Incident Learning Loop**: Submitting a resolution in the **Resolution & Learning Loop** drawer (or via CLI) immediately calls `aretain` so subsequent incidents on that service benefit right away.

---

## Project Structure

```text
incident-memory-agent/
├── .env.example                    # Environment template (Hindsight + OpenAI-compatible LLM)
├── .gitignore                      # Excludes .env, .venv/, caches, and local runtime logs
├── requirements.txt                # Python dependencies
├── README.md                       # Overview, setup, CLI, and demo guide
├── run.py                          # Single-command launcher (FastAPI + Web Console)
├── cli.py                          # CLI utility for health, seed, reset, triage, resolve
├── app/
│   ├── main.py                     # FastAPI app factory & static UI mount
│   ├── config.py                   # Pydantic settings loaded from .env
│   ├── models.py                   # Strict Pydantic schemas
│   ├── api/routes.py               # REST API (/api/health, /api/triage, /api/resolve, /api/memory/*, /api/timeline)
│   └── services/
│       ├── hindsight_memory.py     # Hindsight retain / recall / reflect / seed / reset wrapper
│       ├── llm_client.py           # OpenAI-compatible client with retries, failover, & JSON validation
│       ├── triage_agent.py         # Stateless vs. memory-enriched orchestrator
│       └── timeline_store.py       # Local timeline replay log
├── data/
│   └── incidents_seed.json         # Realistic microservices incidents & preset demo scenarios
├── static/                         # Zero-build dark-mode SRE Console UI
└── tests/                          # Unit & FastAPI integration tests
```

---

## Setup & Running Locally

### 1. Create virtual environment & install dependencies

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Configure `.env`

```bash
copy .env.example .env   # macOS / Linux: cp .env.example .env
```

Edit `.env` with your credentials (never commit `.env` to Git):
- **`HINDSIGHT_BASE_URL`**: `https://api.hindsight.ai` (Hindsight Cloud) or `http://localhost:8888` (local Docker).
- **`HINDSIGHT_API_KEY`**: Your Hindsight API key (if using Hindsight Cloud).
- **`HINDSIGHT_BANK_ID`**: Memory bank namespace (default: `incident-response-demo`).
- **`GROQ_API_KEY`** (or `OPENAI_API_KEY`) & **`LLM_BASE_URL`**: API key and OpenAI-compatible base URL (e.g., Google AI Studio Gemini OpenAI endpoint or Groq `https://api.groq.com/openai/v1`).
- **`PRIMARY_MODEL`**: Default `gemini-3.5-flash-lite` (override in `.env` as needed).
- **`FALLBACK_MODEL`**: Default `qwen/qwen3-32b`.

### 3. Start the Web Console (Single Command)

```bash
python run.py
```

Open **http://127.0.0.1:8000** in your browser.

---

## CLI Usage

```bash
# Verify Hindsight & LLM configuration
python cli.py health

# Reset the Hindsight bank for a clean cold-start run
python cli.py reset

# Seed realistic historical microservices incidents into Hindsight
python cli.py seed

# Triage a preset demo scenario
python cli.py triage --scenario demo-checkout-pool

# Resolve an incident and retain the outcome in Hindsight
python cli.py resolve \
  --incident-id INC-2026-9901 \
  --service checkout-api \
  --root-cause "Unclosed SQLAlchemy session held during external HTTP call" \
  --fix "Move HTTP call outside DB transaction and set SQLALCHEMY_POOL_SIZE=8" \
  --failed "Restarting pods triggered a 90s PgBouncer connection stampede"
```

---

## Running Tests

```bash
pytest -v
```
