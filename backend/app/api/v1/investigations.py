"""Local dataset, EDA and reviewed delivery investigation APIs."""

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from backend.app.analysis.datasets import (
    _connect, get_dataset, list_datasets, low_review_investigation, profile_dataset,
    refresh_olist_snapshot, register_csv, save_mappings,
)

router = APIRouter(prefix="/datasets", tags=["Datasets & EDA"])
investigation_router = APIRouter(prefix="/investigations", tags=["Investigations"])
TOOLS = {"cohort_overview", "late_review_comparison", "delay_bands", "delay_review_association", "segment_comparison"}
MAPPING_KEYS = {"order_id", "actual_delivery", "estimated_delivery", "review_score", "purchase_timestamp",
                "customer_id", "review_answered_at", "review_created_at", "review_id"}


class MappingRequest(BaseModel):
    mappings: dict[str, str]


class PlanRequest(BaseModel):
    dataset_id: str
    question: str = Field(min_length=8, max_length=800)
    mappings: dict[str, str]
    low_review_threshold: int = Field(default=2, ge=1, le=4)
    segments: list[str] = Field(default_factory=list, max_length=2)
    provider: str = "llamacpp"


class PlanUpdate(BaseModel):
    revision: int
    low_review_threshold: int = Field(ge=1, le=4)
    enabled_tools: list[str]
    segments: list[str] = Field(default_factory=list, max_length=2)


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _draft_tool_plan(question: str, provider: str, mappings: dict[str, str],
                     columns: list[dict[str, str]], segments: list[str], default_threshold: int) -> dict[str, Any]:
    """Ask the chosen model for a constrained plan; validate every field before saving it."""
    from langchain_core.messages import HumanMessage, SystemMessage
    from backend.app.agent.llm_factory import LLMFactory, RuleBasedFallbackChatModel

    model = LLMFactory.get_chat_model(provider=provider)
    if isinstance(model, RuleBasedFallbackChatModel):
        raise RuntimeError(f"The selected {provider} provider is unavailable; no provider fallback was used.")
    names = {column["id"]: column["name"] for column in columns}
    mapped_fields = {concept: names[column_id] for concept, column_id in mappings.items() if column_id in names}
    available_tools = sorted(TOOLS)
    available_segments = [{"column_id": column_id, "name": names[column_id]}
                          for column_id in segments if column_id in names]
    response = model.invoke([
        SystemMessage(content=(
            "You are an analysis planner for a fixed delivery and customer-review analytics toolkit. "
            "Return only a JSON object with keys enabled_tools and low_review_threshold. "
            "enabled_tools must be a non-empty array chosen only from the supplied tool allowlist; "
            "low_review_threshold must be an integer from 1 to 4. Never return SQL, code, or unlisted tools. "
            "Prefer the smallest set of tools that answers the question."
        )),
        HumanMessage(content=json.dumps({"question": question, "mapped_fields": mapped_fields,
                         "available_tools": available_tools, "available_segments": available_segments,
                         "default_low_review_threshold": default_threshold}, ensure_ascii=False)),
    ])
    content = response.content
    if not isinstance(content, str):
        raise ValueError("Planner response must be text JSON.")
    match = re.search(r"\{[\s\S]*\}", content)
    if not match:
        raise ValueError("Planner response did not contain a JSON object.")
    proposed = json.loads(match.group(0))
    tools = proposed.get("enabled_tools")
    threshold = proposed.get("low_review_threshold")
    if (not isinstance(tools, list) or not tools or len(tools) > 5
            or len(set(tools)) != len(tools) or any(tool not in TOOLS for tool in tools)):
        raise ValueError("Planner selected an unsupported or invalid tool list.")
    if "segment_comparison" in tools and not available_segments:
        raise ValueError("Planner selected segment comparison without a mapped segment dimension.")
    if isinstance(threshold, bool) or not isinstance(threshold, int) or not 1 <= threshold <= 4:
        raise ValueError("Planner selected a low-review threshold outside the supported 1–4 range.")
    return {"enabled_tools": tools, "low_review_threshold": threshold}


def _deterministic_report(evidence: dict[str, Any], threshold: int) -> str:
    """Build a concise cited report directly from computed aggregates."""
    refs = {measure: f"[E{index}]" for index, (measure, _) in enumerate(evidence.items(), start=1)}
    sections = ["## Analytical findings"]
    comparison = evidence.get("comparison")
    if comparison:
        groups = comparison.get("descriptive_groups", {})
        late, on_time = groups.get("late"), groups.get("on_time_or_early")
        if late and on_time:
            sections.append(
                f"- With low review defined as score ≤ {threshold}, the observed rate was "
                f"{late['low_review_rate'] * 100:.1f}% for late orders ({late['low_reviews']}/{late['n']}) "
                f"and {on_time['low_review_rate'] * 100:.1f}% for on-time/early orders "
                f"({on_time['low_reviews']}/{on_time['n']}); the difference was "
                f"{comparison['risk_difference_percentage_points']:+.1f} percentage points {refs['comparison']}"
            )
        if comparison.get("status") == "ok":
            low, high = comparison["confidence_interval_95"]
            p_value = comparison["p_value"]
            p_text = "p < 0.001" if p_value == 0 or p_value < 0.001 else f"p = {p_value:.3g}"
            sections.append(
                f"- Using one earliest eligible order per customer, the risk difference was "
                f"{comparison['inferential_risk_difference_percentage_points']:+.1f} percentage points "
                f"(95% Newcombe CI {low * 100:.1f} to {high * 100:.1f}; two-sided Fisher exact {p_text}) "
                f"{refs['comparison']}. {comparison['independence_note']}"
            )
        else:
            sections.append(f"- Inferential testing was withheld because a group had fewer than 30 independent observations {refs['comparison']}.")
    bands = evidence.get("delay_bands")
    if bands:
        highest = max(bands, key=lambda item: item["low_review_rate"])
        sections.append(f"- The highest low-review rate among delay bands was {highest['low_review_rate'] * 100:.1f}% for {highest['band'].replace('_', ' ')} ({highest['n']} orders) {refs['delay_bands']}.")
    association = evidence.get("delay_review_association")
    if association and association.get("status") == "exploratory":
        sections.append(f"- Spearman's rank correlation between delay and review score was ρ = {association['coefficient']:.3f} (n={association['n']}) {refs['delay_review_association']}; this is exploratory.")
    segment_comparison = evidence.get("segment_comparison")
    if segment_comparison:
        segment_values = [value for dimension in segment_comparison["dimensions"] for value in dimension["values"]
                          if value.get("q_value_bh") is not None and value["q_value_bh"] < 0.05]
        if segment_values:
            examples = sorted(segment_values, key=lambda value: value["low_review_rate"], reverse=True)[:3]
            states = "; ".join(f"{item['value']}: {item['low_review_rate'] * 100:.1f}% (q={item['q_value_bh']:.3g})" for item in examples)
            sections.append(f"- Among the selected segments, these groups had corrected evidence of different low-review rates: {states} {refs['segment_comparison']}.")
        else:
            sections.append(f"- No selected segment comparison passed the within-dimension Benjamini–Hochberg threshold of 0.05 {refs['segment_comparison']}.")
    sections.append("## Interpretation and next step")
    sections.append("These are observational associations and do not establish causation. Review the evidence table and assess whether the pattern holds after accounting for order status, purchase period, and other customer or logistics factors.")
    return "\n\n".join(sections)


def _run_job(run_id: str, dataset_id: str, mappings: dict[str, str], threshold: int,
             enabled_tools: list[str], segments: list[str]) -> None:
    now = _stamp()
    with _connect() as conn:
        conn.execute("UPDATE analysis_runs SET status='running',updated_at=? WHERE id=?", (now, run_id))
        conn.execute("UPDATE investigations SET status='running',updated_at=? WHERE id=(SELECT investigation_id FROM analysis_runs WHERE id=?)", (now, run_id))
    try:
        result = low_review_investigation(dataset_id, mappings, threshold, enabled_tools, segments)
        evidence = {key: result[key] for key in ("quality", "groups", "comparison", "delay_bands",
                    "delay_review_association", "segment_comparison") if key in result}
        result["evidence"] = [{"id": f"E{index}", "measure": key, "result": value}
                              for index, (key, value) in enumerate(evidence.items(), start=1)]
        result["report_markdown"] = _deterministic_report(evidence, threshold)
        result["narrative_status"] = "deterministic"
        result["report_source"] = "validated_aggregate_evidence"
        with _connect() as conn:
            conn.execute("UPDATE analysis_runs SET status='succeeded',result_json=?,updated_at=? WHERE id=?",
                         (json.dumps(result, default=str), _stamp(), run_id))
            conn.execute("UPDATE investigations SET status='succeeded',updated_at=? WHERE id=(SELECT investigation_id FROM analysis_runs WHERE id=?)", (_stamp(), run_id))
    except Exception as exc:
        with _connect() as conn:
            conn.execute("UPDATE analysis_runs SET status='failed',error=?,updated_at=? WHERE id=?",
                         (str(exc)[:1000], _stamp(), run_id))
            conn.execute("UPDATE investigations SET status='failed',updated_at=? WHERE id=(SELECT investigation_id FROM analysis_runs WHERE id=?)", (_stamp(), run_id))


@router.post("/upload", status_code=201)
async def upload_csv(file: UploadFile = File(...)) -> dict[str, Any]:
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(415, "Upload a .csv file.")
    try:
        content = await file.read(100 * 1024 * 1024 + 1)
        return register_csv(file.filename, content)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/olist/refresh", status_code=201)
def refresh_olist() -> dict[str, Any]:
    try:
        return refresh_olist_snapshot()
    except Exception as exc:
        raise HTTPException(503, f"Olist snapshot refresh failed: {exc}") from exc


@router.get("")
def datasets() -> list[dict[str, Any]]:
    return list_datasets()


@router.get("/{dataset_id}")
def dataset(dataset_id: str) -> dict[str, Any]:
    try:
        item = get_dataset(dataset_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"id": item["id"], "version": item["version"], "name": item["name"],
            "columns": json.loads(item["columns_json"]), "mappings": json.loads(item["mappings_json"]),
            "profiled": bool(item["profile_json"])}


@router.post("/{dataset_id}/mappings")
def mappings(dataset_id: str, request: MappingRequest) -> dict[str, Any]:
    try:
        return save_mappings(dataset_id, request.mappings)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/{dataset_id}/profile")
def profile(dataset_id: str) -> dict[str, Any]:
    try:
        return profile_dataset(dataset_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/{dataset_id}/eda")
def generic_eda(dataset_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Return selected-column descriptions/correlations; identifiers are not accepted as features."""
    try:
        dataset_row = get_dataset(dataset_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    requested = body.get("columns", [])
    known = {column["id"] for column in json.loads(dataset_row["columns_json"])}
    if (not isinstance(requested, list) or not requested or len(requested) > 8
            or any(not isinstance(column, str) for column in requested)
            or len(set(requested)) != len(requested) or any(column not in known for column in requested)):
        raise HTTPException(400, "Choose between 1 and 8 valid column IDs.")
    import duckdb
    con = duckdb.connect()
    try:
        rel = con.read_csv(dataset_row["path"], all_varchar=True, sample_size=-1)
        rel.create_view("csv_source")
        con.execute("CREATE TEMP TABLE source AS SELECT * FROM csv_source")
        # Generic EDA returns deterministic value frequencies; no model can invent rows.
        columns = {column["id"]: column["name"] for column in json.loads(dataset_row["columns_json"])}
        outputs = []
        numeric_columns: list[tuple[str, str]] = []
        for cid in requested:
            name = columns[cid].replace('"', '""')
            top_values = [
                {"value": row[0], "count": int(row[1])} for row in con.execute(
                    f'SELECT "{name}", count(*) AS n FROM source GROUP BY 1 ORDER BY n DESC LIMIT 20').fetchall()]
            output: dict[str, Any] = {"column_id": cid, "top_values": top_values}
            identifier = bool(re.search(r"(^|_)(id|uuid|identifier)$", columns[cid].lower()))
            numeric = con.execute(f"""SELECT count(try_cast(nullif(trim("{name}"), '') AS DOUBLE)),
                count(*) FROM source""").fetchone()
            if not identifier and numeric[1] and numeric[0] / numeric[1] >= 0.8:
                numeric_columns.append((cid, name))
                output["numeric_profile"] = con.execute(f"""SELECT min(try_cast(nullif(trim("{name}"), '') AS DOUBLE)),
                    quantile_cont(try_cast(nullif(trim("{name}"), '') AS DOUBLE), 0.5),
                    avg(try_cast(nullif(trim("{name}"), '') AS DOUBLE)),
                    max(try_cast(nullif(trim("{name}"), '') AS DOUBLE)) FROM source""").fetchone()
                output["numeric_profile"] = {"min": output["numeric_profile"][0], "median": output["numeric_profile"][1],
                                             "mean": output["numeric_profile"][2], "max": output["numeric_profile"][3]}
            else:
                output["inferred_type"] = "categorical_or_text"
            outputs.append(output)
        correlations = []
        for left_index, (left_id, left) in enumerate(numeric_columns):
            for right_id, right in numeric_columns[left_index + 1:]:
                value = con.execute(f"""SELECT corr(try_cast(nullif(trim("{left}"), '') AS DOUBLE),
                    try_cast(nullif(trim("{right}"), '') AS DOUBLE)) FROM source""").fetchone()[0]
                correlations.append({"left_column_id": left_id, "right_column_id": right_id,
                                     "pearson_correlation": value, "interpretation": "descriptive association; not causation"})
        return {"dataset_id": dataset_id, "version": dataset_row["version"], "columns": outputs,
                "numeric_correlations": correlations, "correlations_exclude_identifiers": True}
    finally:
        con.close()


@investigation_router.post("/plans", status_code=201)
def create_plan(request: PlanRequest) -> dict[str, Any]:
    try:
        dataset_row = get_dataset(request.dataset_id)
        valid_ids = {column["id"] for column in json.loads(dataset_row["columns_json"])}
        if any(column_id not in valid_ids for column_id in request.mappings.values()):
            raise ValueError("Mappings must refer to column IDs in this dataset version.")
        if any(key not in MAPPING_KEYS for key in request.mappings):
            raise ValueError("Mappings contain an unsupported business field.")
        required = {"order_id", "actual_delivery", "estimated_delivery", "review_score"}
        if not required.issubset(request.mappings):
            raise ValueError("Map order_id, actual_delivery, estimated_delivery, and review_score before drafting a plan.")
        if len({request.mappings[key] for key in required}) != len(required):
            raise ValueError("The four required analysis fields must map to four different columns.")
        if len(request.segments) > 2 or any(segment not in valid_ids for segment in request.segments):
            raise ValueError("Choose up to two valid segment column IDs.")
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if request.provider not in {"llamacpp", "gemini"}:
        raise HTTPException(400, "Choose llamacpp or gemini explicitly.")
    if request.provider == "gemini":
        from backend.app.core.config import get_settings
        key = get_settings().GEMINI_API_KEY
        if not key or key == "your_gemini_api_key_here":
            raise HTTPException(400, "Gemini is selected but GEMINI_API_KEY is not configured.")
    try:
        model_plan = _draft_tool_plan(request.question, request.provider, request.mappings,
                                      json.loads(dataset_row["columns_json"]), request.segments,
                                      request.low_review_threshold)
    except Exception as exc:
        raise HTTPException(502, f"Could not draft a plan with the selected provider: {exc}") from exc
    plan_id = str(uuid.uuid4())
    plan = {"question": request.question, "dataset_id": request.dataset_id,
            "dataset_version": dataset_row["version"], "mappings": request.mappings,
            "low_review_threshold": model_plan["low_review_threshold"],
            "enabled_tools": model_plan["enabled_tools"],
            "segments": request.segments, "provider": request.provider, "planner_status": "validated",
            "limitations": ["Observational associations do not establish causation."], "validated": True}
    now = _stamp()
    with _connect() as conn:
        conn.execute("INSERT INTO investigations VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (plan_id, request.dataset_id, dataset_row["version"], 1, "draft", request.question,
                      json.dumps(plan), None, now, now))
    return {"id": plan_id, "revision": 1, "status": "draft", "plan": plan}


@investigation_router.get("/plans/{plan_id}")
def get_plan(plan_id: str) -> dict[str, Any]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM investigations WHERE id=?", (plan_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Investigation plan not found.")
    return {"id": row["id"], "revision": row["revision"], "status": row["status"], "plan": json.loads(row["plan_json"])}


@investigation_router.get("")
def investigation_history() -> list[dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute("""SELECT i.id investigation_id, i.dataset_id, i.dataset_version,
            i.status investigation_status, i.question, i.created_at, r.id run_id,
            r.status run_status, r.updated_at run_updated_at
            FROM investigations i LEFT JOIN analysis_runs r ON r.investigation_id=i.id
            ORDER BY i.created_at DESC LIMIT 50""").fetchall()
    return [dict(row) for row in rows]


@investigation_router.put("/plans/{plan_id}")
def update_plan(plan_id: str, request: PlanUpdate) -> dict[str, Any]:
    if not request.enabled_tools or len(request.enabled_tools) > 5 or len(set(request.enabled_tools)) != len(request.enabled_tools) or any(tool not in TOOLS for tool in request.enabled_tools):
        raise HTTPException(400, "Plan tools must be selected from the supported tool list (maximum five).")
    if "segment_comparison" in request.enabled_tools and not request.segments:
        raise HTTPException(400, "Select at least one segment dimension to run segment comparison.")
    with _connect() as conn:
        row = conn.execute("SELECT * FROM investigations WHERE id=?", (plan_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Investigation plan not found.")
        if row["status"] != "draft" or row["revision"] != request.revision:
            raise HTTPException(409, "Plan changed or was already approved; fetch the latest draft.")
        plan = json.loads(row["plan_json"])
        dataset = get_dataset(row["dataset_id"], row["dataset_version"])
        known_columns = {column["id"] for column in json.loads(dataset["columns_json"])}
        if any(segment not in known_columns for segment in request.segments):
            raise HTTPException(400, "Segment dimensions must refer to mapped dataset column IDs.")
        plan.update({"low_review_threshold": request.low_review_threshold,
                     "enabled_tools": request.enabled_tools, "segments": request.segments, "validated": True})
        revision = row["revision"] + 1
        conn.execute("UPDATE investigations SET revision=?,plan_json=?,updated_at=? WHERE id=?",
                     (revision, json.dumps(plan), _stamp(), plan_id))
    return {"id": plan_id, "revision": revision, "status": "draft", "plan": plan}


@investigation_router.post("/plans/{plan_id}/runs", status_code=202)
def start_run(plan_id: str, background: BackgroundTasks) -> dict[str, Any]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM investigations WHERE id=?", (plan_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Investigation plan not found.")
        if row["status"] != "draft":
            raise HTTPException(409, "Only a draft plan can be approved and run.")
        plan = json.loads(row["plan_json"])
        now, run_id = _stamp(), str(uuid.uuid4())
        conn.execute("UPDATE investigations SET status='approved',updated_at=? WHERE id=?", (now, plan_id))
        conn.execute("INSERT INTO analysis_runs(id,investigation_id,status,created_at,updated_at) VALUES(?,?,?,?,?)",
                     (run_id, plan_id, "queued", now, now))
    background.add_task(_run_job, run_id, row["dataset_id"], plan["mappings"], plan["low_review_threshold"],
                        plan["enabled_tools"], plan["segments"])
    return {"run_id": run_id, "status": "queued"}


@investigation_router.get("/runs/{run_id}")
def get_run(run_id: str) -> dict[str, Any]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM analysis_runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Analysis run not found.")
    return {"run_id": row["id"], "status": row["status"],
            "result": json.loads(row["result_json"]) if row["result_json"] else None, "error": row["error"]}
