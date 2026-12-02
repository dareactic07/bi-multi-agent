# Project State and Local Setup

This guide reflects the current repository. The application uses FastAPI, LangGraph, DuckDB with the PostgreSQL scanner, PostgreSQL 16, and a Next.js frontend. Gemini is the primary model provider. Without a Gemini API key, the rule based fallback only supports a small set of query patterns and is intended for smoke testing.

## Requirements

- Windows 10/11 with PowerShell
- Python 3.12, `uv`, Node.js 20 or newer, Git, and Docker Desktop
- Internet access for installing dependencies and downloading the Olist dataset
- A Gemini API key for natural language analysis beyond the limited fallback

## First run

From the cloned repository root:

```powershell
Copy-Item .env.example .env
# Add GEMINI_API_KEY to .env for real Gemini answers.
uv sync --extra test
docker compose up -d
Get-Content backend/app/db/schema.sql -Raw | docker exec -i olist_postgres psql -U olist_admin -d olist_db
uv run python backend/scripts/seed_olist.py
docker exec olist_postgres psql -U olist_admin -d olist_db -c "SELECT count(*) FROM orders;"
```

The expected order count is 99,441. Configure `KAGGLE_API_TOKEN` in `.env` if Kaggle requires authentication, or download the Olist dataset ZIP in a browser and extract its CSV files into `data/raw`. The seed appends rows and refuses to seed if `customers` already contains data. To rebuild the local database, `docker compose down -v`, then repeat the startup, schema, and seed commands. This removes the local database volume.

Start the backend and frontend in separate PowerShell windows:

```powershell
uv run uvicorn backend.app.main:app --reload --port 8000
```

```powershell
Set-Location frontend
npm ci
npm run dev
```

Open `http://localhost:3000`; API docs are at `http://localhost:8000/docs` and health is at `http://localhost:8000/health`.

## Verification

```powershell
uv run pytest -v
Set-Location frontend
npm run build
```

The default pytest suite uses the configured database and fixture-backed tests in CI. Full-dataset benchmarks are marked for local runs after seeding:

```powershell
$env:FULL_OLIST_TESTS = "1"
uv run pytest backend/tests/test_golden_benchmarks.py -v
```

Run the 30-question end-to-end Gemini evaluation on the full seeded dataset with:

```powershell
uv run python backend/scripts/evaluate_agent.py
```

The command writes JSON to `reports/agent-evaluation.json`; review each case, especially narrative correctness and unsupported questions, before quoting aggregate metrics. Evaluation invokes the configured Gemini model and may consume API quota.

## Current claims

The project has a read-only SQL validation path, bounded query-generation retries, SSE progress updates, and interactive charts. It has not yet established a production security guarantee or a measured agent accuracy/performance result. Use evaluation output and CI results to support future resume claims; do not copy historical test totals or latency claims from older drafts.
