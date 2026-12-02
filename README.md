# 📊 Autonomous Business Intelligence Multi-Agent System (Olist BI)

[![CI Pipeline](https://github.com/abijithrs/bi-multi-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/abijithrs/bi-multi-agent/actions)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![Next.js 14](https://img.shields.io/badge/next.js-14.2-black.svg)](https://nextjs.org/)
[![DuckDB](https://img.shields.io/badge/DuckDB-0.10+-yellow.svg)](https://duckdb.org/)
[![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-blue.svg)](https://www.postgresql.org/)

A conversational **Autonomous Business Intelligence (BI) Multi-Agent System** that translates natural language business questions into AST-validated DuckDB queries against the Olist PostgreSQL dataset, retries failed SQL generation up to three attempts, and streams results to interactive Recharts dashboards through Server-Sent Events (SSE).

---

## 🌟 Key Architecture & Highlights

- **Read-Only SQL Guardrails**: Abstract Syntax Tree parsing via `sqlglot` rejects destructive statements, multi-statement queries, and unknown tables. PostgreSQL is attached with read-only permissions.
- **Microsecond Columnar OLAP**: Embedded DuckDB attaches directly to containerized PostgreSQL in `READ_ONLY` mode via `postgres_scanner`, querying ~550,000 records in memory with zero data duplication.
- **4-Agent Collaborative Pod (LangGraph)**:
  1. **🔍 Chief Orchestrator**: Prunes the 7-table schema to only relevant tables and business metrics.
  2. **📝 SQL Engineer**: Generates few-shot DuckDB SQL grounded in `semantic_layer.yaml`.
  3. **🛡️ Data QA Critic**: Adversarially evaluates query safety, join keys, and business logic.
  4. **📊 BI Storyteller**: Synthesizes executive bullet points and dynamic Recharts JSON specs.
- **Bounded Retry Loop**: Failed candidate queries are sent through a bounded reflection loop (up to 3 generated attempts).
- **Adaptive Visualization Frontend**: Next.js 14 App Router, TypeScript, and Tailwind CSS dynamically rendering `<BarChart>`, `<LineChart>`, `<AreaChart>`, `<PieChart>`, or `<MetricCard>`.

---

## 🏗️ System Workflow

```mermaid
flowchart TD
    UserQuery["User Natural Language Query"] --> Orchestrator["🔍 1. Chief Orchestrator\n(Classify Intent & Prune Schema)"]
    Orchestrator --> SQLEngineer["📝 2. SQL Engineer\n(Generate DuckDB SQL + Reflection Context)"]
    SQLEngineer --> Critic{"🛡️ 3. Data Critic\n(AST & Business Metric Audit)"}
    
    Critic -- "❌ Reject (Attempts < 3)" --> SQLEngineer
    Critic -- "✅ Validated" --> Executor["⚡ 4. DuckDB OLAP Engine\n(In-Memory Columnar Execution)"]
    
    Executor -- "❌ DB Error (Attempts < 3)" --> SQLEngineer
    Executor -- "✅ Query Result (99k orders)" --> Storyteller["📊 5. BI Storyteller\n(Insights & Dynamic Recharts Spec)"]
    Critic -- "❌ Max Retries Exceeded" --> Storyteller
    Executor -- "❌ Max Retries Exceeded" --> Storyteller
    
    Storyteller --> SSEStream["📡 Real-Time SSE Stream & Next.js 14 Dashboard"]
```

---

## 🚀 Quick Start Guide

### 1. Prerequisites
- Docker Desktop (running)
- Python 3.12 and `uv`
- Node.js LTS (v20+)

### 2. Environment Configuration
```powershell
# Copy the environment file template
Copy-Item .env.example .env
uv sync --locked --extra test
```

### 3. Spin Up PostgreSQL & Seed Dataset
```powershell
# Start PostgreSQL 16 container
docker compose up -d

# Create tables before seeding (schema.sql drops and recreates Olist tables)
Get-Content backend/app/db/schema.sql -Raw | docker exec -i olist_postgres psql -U olist_admin -d olist_db

# Optional: configure KAGGLE_API_TOKEN in .env, or extract the Kaggle ZIP into data/raw
# Seed the ~550,000 records (99,441 orders)
uv run python backend/scripts/seed_olist.py
```

### 4. Run the Backend API
```powershell
# Run FastAPI server on port 8000
uv run uvicorn backend.app.main:app --reload --port 8000
```
- Swagger API Docs: [http://localhost:8000/docs](http://localhost:8000/docs)
- Health Check: [http://localhost:8000/health](http://localhost:8000/health)

### 5. Run the Next.js Frontend
```powershell
cd frontend
npm.cmd install
npm.cmd run dev
```
- Dashboard UI: [http://localhost:3000](http://localhost:3000)

---

## 🧪 Tests & Agent Evaluation

Run the automated test suite:

```powershell
$env:DEFAULT_LLM_PROVIDER = "mock"
uv run pytest -v
```

The mock provider keeps tests deterministic and avoids external API calls, regardless of which provider is selected in `.env`.

The full Olist benchmark cases are separate from CI. After seeding the complete dataset, run them with `$env:FULL_OLIST_TESTS = "1"; uv run pytest backend/tests/test_golden_benchmarks.py -v`.

Run the 30-question end-to-end Gemini evaluation on the complete dataset with:

```powershell
uv run python backend/scripts/evaluate_agent.py
```

This requires a Gemini API key and writes `reports/agent-evaluation.json`. Review per-question correctness and unsupported requests before quoting metrics. API usage depends on the model and run.

### Local inference with llama.cpp (Windows + NVIDIA GPU)

The app can use a local `llama-server` through its OpenAI-compatible API. From the repository root, download a pinned CUDA 12 build and the Qwen2.5-Coder 3B Q4_K_M GGUF model, then launch the server:

```powershell
powershell -ExecutionPolicy Bypass -File .\backend\scripts\install_llamacpp.ps1
powershell -ExecutionPolicy Bypass -File .\backend\scripts\start_llamacpp.ps1
```

In another terminal, set `DEFAULT_LLM_PROVIDER=llamacpp` in `.env` and run the backend normally. The default endpoint is `http://localhost:8080/v1`; model alias is `qwen2.5-coder-3b`. The server uses a 4K context and partial GPU offload to fit a 4 GB GPU; edit `--gpu-layers` in the start script if VRAM headroom differs. Check `http://localhost:8080/health` before starting the app. Model and executable downloads are stored under ignored `.models/` and `.local/` folders.

## Data investigator: profiling and delivery/review analysis

Open [http://localhost:3000/investigate](http://localhost:3000/investigate) after starting the frontend and API. The investigator accepts UTF-8 CSV files (100 MiB, 250,000 rows, and 100 columns maximum) or can refresh an immutable snapshot from the locally seeded Olist database. Uploads and analysis metadata are stored under the ignored `data/workspace/` directory; back up that folder if you need to retain local investigation history.

The workflow profiles every column, lets you map delivery and review fields, and asks the selected model to draft an editable tool plan from a fixed allowlist. A run starts only when you select **Run investigation**. The planner uses one model call and cannot generate SQL or code. The final report is assembled from validated statistics, not free-form model text, so figures, evidence references, and interpretation stay aligned. For CSV data, map `order_id`, actual delivery, estimated delivery, and review score; map customer ID when available. The Olist snapshot supplies defaults and aggregates item and review tables to one row per order. If review timestamp/ID fields are mapped, the latest review is selected deterministically. Significance tests use one earliest eligible order per customer when a customer ID is available; otherwise the result discloses that order independence is assumed.

The statistical tools report low-review rates, a Newcombe 95% interval and two-sided Fisher exact test when both independent groups have at least 30 observations, delay bands, exploratory Spearman association, and top segments selected by size before outcomes are compared. Segment comparisons use Fisher exact tests and Benjamini-Hochberg correction within each selected dimension. These are observational results and do not establish causality. The selected llama.cpp or Gemini model receives the question and mapped field names to propose tools; it receives no row-level data and cannot run SQL or Python. Missing local model service or Gemini configuration prevents plan creation, rather than silently switching providers.

The main endpoints are `POST /api/v1/datasets/upload`, `POST /api/v1/datasets/olist/refresh`, `POST /api/v1/datasets/{id}/profile`, `POST /api/v1/datasets/{id}/eda`, `POST /api/v1/investigations/plans`, and `POST /api/v1/investigations/plans/{id}/runs`. Run and history endpoints are listed in Swagger at [http://localhost:8000/docs](http://localhost:8000/docs).

---

## 📂 Repository Structure

```
bi-multi-agent/
├── backend/
│   ├── app/
│   │   ├── agent/             # LangGraph 4-agent pod & LLM factory
│   │   │   ├── nodes/         # Orchestrator, SQL Engineer, Critic, Executor, Storyteller
│   │   │   ├── graph.py       # State machine with 3-attempt reflection loop
│   │   │   ├── llm_factory.py # Gemini & Ollama dual provider + fallback
│   │   │   ├── prompts.py     # Agent system prompts & few-shot examples
│   │   │   └── state.py       # Pydantic AgentState & ChartSpec schemas
│   │   ├── api/v1/            # FastAPI routes: /chat, /query, /validate, /schema, /metrics
│   │   ├── core/              # Config, semantic_layer.yaml, and sqlglot validator
│   │   ├── db/                # DuckDB OLAP manager & PostgreSQL DDL schemas
│   │   └── main.py            # FastAPI entry point with CORS & Lifespan
│   ├── scripts/               # Automated Kaggle Olist ETL pipeline
│   └── tests/                 # 45 unit, integration, and benchmark tests
├── frontend/
│   ├── src/
│   │   ├── app/               # Next.js 14 App Router (page.tsx, layout.tsx, globals.css)
│   │   ├── components/        # AdaptiveChart, SQLInspector, AgentThinkingTimeline, MetricCardsGrid
│   │   ├── hooks/             # useAgentChat (SSE stream consumer over fetch)
│   │   └── types/             # TypeScript interfaces for charts, queries, and steps
│   └── package.json
├── docker/                    # Docker initialization scripts & read-only user setup
├── docs/                      # ARCHITECTURE.md & PROJECT_STATE_AND_RESUME_GUIDE.md
├── docker-compose.yml         # Containerized PostgreSQL 16
└── pytest.ini                 # Pytest configuration
```

---

## 📜 License
MIT License.
