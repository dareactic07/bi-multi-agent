"""Run the versioned end-to-end natural-language BI evaluation set."""
import argparse
import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
CASES = ROOT / "backend" / "eval" / "questions.json"

from backend.app.agent.graph import bi_agent_app
from backend.app.core.config import get_settings
from backend.app.db.duckdb_client import get_duckdb_manager


def normalized(rows):
    return sorted((json.dumps(sorted(row.values(), key=lambda item: str(item)), default=str) for row in rows))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="reports/agent-evaluation.json")
    args = parser.parse_args()
    if not get_settings().GEMINI_API_KEY and not os.getenv("GEMINI_API_KEY"):
        raise SystemExit("Set GEMINI_API_KEY in .env to run the model evaluation.")
    if get_settings().DEFAULT_LLM_PROVIDER.lower() != "gemini":
        raise SystemExit("Set DEFAULT_LLM_PROVIDER=gemini in .env; this evaluation is calibrated for Gemini.")
    questions = json.loads(CASES.read_text(encoding="utf-8"))
    db = get_duckdb_manager()
    results = []
    for case in questions:
        started = time.perf_counter()
        error = None
        state = {}
        try:
            state = bi_agent_app.invoke({"user_query": case["question"], "reflection_count": 0, "reflection_history": []})
            succeeded = bool(state.get("query_result")) and not state.get("is_terminal_error")
            expected = case.get("reference_sql")
            correct = None
            if succeeded and expected:
                reference = db.execute_query(expected)
                correct = normalized(state["query_result"]["rows"]) == normalized(reference["rows"])
            if not case.get("answerable", True):
                answer = (state.get("insights") or "").lower()
                succeeded = any(word in answer for word in ("cannot answer", "not available", "unsupported", "unable"))
                correct = succeeded
        except Exception as exc:
            error = str(exc)
            succeeded = False
            correct = False if case.get("reference_sql") or not case.get("answerable", True) else None
        results.append({
            "id": case["id"], "question": case["question"], "answerable": case.get("answerable", True),
            "success": succeeded, "result_match": correct, "attempts": state.get("reflection_count", 0),
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "sql": state.get("generated_sql"), "insights": state.get("insights"), "error": error,
        })
        print(f"{case['id']}: success={succeeded} result_match={correct}")
    latencies = [row["latency_ms"] for row in results]
    sorted_latencies = sorted(latencies)
    report = {
        "dataset": "Olist Brazilian E-Commerce", "model": get_settings().GEMINI_MODEL,
        "date_utc": datetime.now(timezone.utc).isoformat(), "question_count": len(results),
        "success_rate": sum(row["success"] for row in results) / len(results),
        "result_match_rate": sum(row["result_match"] is True for row in results) / len(results),
        "median_latency_ms": statistics.median(latencies),
        "p95_latency_ms": sorted_latencies[max(0, int(len(sorted_latencies) * .95) - 1)],
        "api_cost": None,
        "cases": results,
    }
    destination = ROOT / args.output
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(f"Report: {destination}")


if __name__ == "__main__":
    main()
