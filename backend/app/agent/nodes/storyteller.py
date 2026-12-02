"""Executive BI Storyteller Agent Node.

Synthesizes executive business takeaways and constructs typed Recharts JSON specifications.
"""

import json
import logging
from numbers import Number
from typing import Any, Dict, List, Optional
from langchain_core.messages import HumanMessage, SystemMessage
from backend.app.agent.llm_factory import LLMFactory
from backend.app.agent.prompts import STORYTELLER_SYSTEM_PROMPT
from backend.app.agent.state import AgentState, ChartSpec

logger = logging.getLogger(__name__)


def build_fallback_chart_spec(
    user_query: str,
    columns: List[str],
    rows: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Dynamically infer an appropriate Recharts chart specification from column names and types."""
    if not rows or not columns:
        return {
            "chart_type": "metric_card",
            "title": "Query Result",
            "x_axis_key": "",
            "y_axis_keys": [],
            "data": [],
            "summary": "No data returned for this query.",
        }

    # If single row / KPI
    if len(rows) == 1:
        metric_col = columns[-1]
        return {
            "chart_type": "metric_card",
            "title": f"Summary: {metric_col.replace('_', ' ').title()}",
            "x_axis_key": columns[0],
            "y_axis_keys": [metric_col],
            "data": rows,
            "summary": f"Calculated value: {rows[0].get(metric_col)}",
        }

    # Determine X-axis and Y-axis keys
    x_key = columns[0]
    numeric_keys = [
        col for col in columns[1:]
        if any(isinstance(rows[0].get(col), (int, float)) for _ in [0])
    ]
    if not numeric_keys:
        numeric_keys = [columns[-1]]

    # Choose chart type based on dimension
    lower_x = x_key.lower()
    if any(k in lower_x for k in ["date", "month", "year", "time", "day"]):
        chart_type = "line"
    elif "share" in user_query.lower() or "distribution" in user_query.lower() or "type" in lower_x:
        chart_type = "pie"
    else:
        chart_type = "bar"

    return {
        "chart_type": chart_type,
        "title": user_query[:60].title(),
        "x_axis_key": x_key,
        "y_axis_keys": numeric_keys,
        "data": rows[:25],
        "summary": f"Visual breakdown across {len(rows)} data points.",
    }


def normalize_chart_spec(
    raw_chart: Any,
    user_query: str,
    columns: List[str],
    rows: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Repair model-proposed chart fields against the actual query result schema."""
    if not isinstance(raw_chart, dict):
        raw_chart = {}

    if not columns or not rows:
        return build_fallback_chart_spec(user_query, columns, rows)

    numeric_columns = [
        column
        for column in columns
        if any(
            isinstance(row.get(column), Number) and not isinstance(row.get(column), bool)
            for row in rows
        )
    ]
    if not numeric_columns:
        return build_fallback_chart_spec(user_query, columns, rows)

    raw_y_keys = raw_chart.get("y_axis_keys", [])
    if isinstance(raw_y_keys, str):
        raw_y_keys = [raw_y_keys]
    if not isinstance(raw_y_keys, list):
        raw_y_keys = []
    y_keys = [key for key in raw_y_keys if isinstance(key, str) and key in numeric_columns]
    if not y_keys:
        y_keys = numeric_columns

    title = raw_chart.get("title")
    if not isinstance(title, str) or not title.strip():
        title = f"Summary: {numeric_columns[0].replace('_', ' ').title()}" if len(rows) == 1 else user_query[:60].title()
    summary = raw_chart.get("summary")
    if not isinstance(summary, str):
        summary = f"Calculated value: {rows[0].get(y_keys[0])}" if len(rows) == 1 else f"Visual breakdown across {len(rows)} data points."

    # A one-row result has no category dimension. Render its first numeric measure as a KPI.
    if len(rows) == 1:
        metric_key = y_keys[0]
        return {
            "chart_type": "metric_card",
            "title": title,
            "x_axis_key": metric_key,
            "y_axis_keys": [metric_key],
            "data": rows[:30],
            "summary": summary,
        }

    dimensions = [column for column in columns if column not in numeric_columns]
    proposed_x = raw_chart.get("x_axis_key")
    x_key = proposed_x if isinstance(proposed_x, str) and proposed_x in dimensions else (dimensions[0] if dimensions else columns[0])

    valid_chart_types = {"bar", "line", "area", "pie"}
    chart_type = raw_chart.get("chart_type")
    if not isinstance(chart_type, str) or chart_type not in valid_chart_types:
        lowered_x = x_key.lower()
        if any(token in lowered_x for token in ("date", "month", "year", "time", "day")):
            chart_type = "line"
        elif any(token in user_query.lower() for token in ("share", "distribution")):
            chart_type = "pie"
        else:
            chart_type = "bar"
    if chart_type == "pie":
        y_keys = y_keys[:1]

    return {
        "chart_type": chart_type,
        "title": title,
        "x_axis_key": x_key,
        "y_axis_keys": y_keys,
        "data": rows[:30],
        "summary": summary,
    }


def build_analytical_insights(
    user_query: str,
    columns: List[str],
    rows: List[Dict[str, Any]],
) -> str:
    """Write concise, reproducible comparisons from the executed result rows."""
    if not rows or not columns:
        return "### Executive readout\n\nThe query completed without any rows to analyze."

    numeric_columns = [
        column
        for column in columns
        if any(
            isinstance(row.get(column), Number) and not isinstance(row.get(column), bool)
            for row in rows
        )
    ]
    if not numeric_columns:
        return (
            "### Executive readout\n\n"
            f"The query returned **{len(rows):,} rows**. The result has no numeric measure to compare, "
            "so the table below is the clearest summary of this result."
        )

    metric = numeric_columns[0]
    metric_label = metric.replace("_", " ").lower()
    lowered_metric = metric.lower()
    is_currency = any(token in lowered_metric for token in ("revenue", "sales", "gmv", "price", "amount", "value"))

    def fmt(value: Any) -> str:
        if not isinstance(value, Number):
            return str(value)
        if is_currency:
            return f"${float(value):,.2f}"
        if float(value).is_integer():
            return f"{int(value):,}"
        return f"{float(value):,.2f}"

    if len(rows) == 1:
        return (
            "### Executive readout\n\n"
            f"**{metric_label.title()}: {fmt(rows[0].get(metric))}.** "
            "This is a single aggregate result, so it does not support a segment comparison."
        )

    dimensions = [column for column in columns if column not in numeric_columns]
    dimension = dimensions[0] if dimensions else columns[0]
    is_time_series = any(token in dimension.lower() for token in ("date", "month", "year", "time", "day"))

    if is_time_series:
        ordered = rows
    else:
        ordered = sorted(rows, key=lambda row: float(row.get(metric) or 0), reverse=True)

    leader = ordered[0]
    leader_value = float(leader.get(metric) or 0)
    leader_name = str(leader.get(dimension, "Top result"))
    def display_label(value: Any) -> str:
        return str(value).replace("_", " ").strip().title()

    lines = ["### Executive readout", ""]

    if is_time_series:
        peak = max(ordered, key=lambda row: float(row.get(metric) or 0))
        peak_name = display_label(peak.get(dimension, "Peak period"))
        lines.append(f"**{peak_name} was the peak period**, with {fmt(peak.get(metric))} in {metric_label}.")
        first_value = float(ordered[0].get(metric) or 0)
        last_value = float(ordered[-1].get(metric) or 0)
        if first_value and first_value != last_value:
            change = last_value - first_value
            change_pct = abs(change / first_value) * 100
            direction = "increased" if change > 0 else "decreased"
            lines.append("")
            lines.append(
                f"From {ordered[0].get(dimension)} to {ordered[-1].get(dimension)}, "
                f"{metric_label} {direction} by {fmt(abs(change))} ({change_pct:.1f}%)."
            )
    else:
        leader_name = display_label(leader_name)
        lines.append(f"**{leader_name} ranked first at {fmt(leader.get(metric))} in {metric_label}.**")
        runner_up = ordered[1]
        runner_value = float(runner_up.get(metric) or 0)
        gap = leader_value - runner_value
        if runner_value > 0 and gap >= 0:
            gap_pct = gap / runner_value * 100
            lines.append(
                f"It led {display_label(runner_up.get(dimension))} by {fmt(gap)} "
                f"({gap_pct:.1f}% over the runner-up)."
            )

        values = [float(row.get(metric) or 0) for row in ordered]
        total = sum(values)
        observations = []
        if len(ordered) >= 3 and total > 0 and all(value >= 0 for value in values):
            top_count = min(3, len(ordered))
            top_total = sum(values[:top_count])
            observations.append(
                f"The top {top_count} returned results contribute {fmt(top_total)} "
                f"({top_total / total * 100:.1f}% of the returned total)."
            )

        if len(ordered) >= 3:
            trailing = ordered[-1]
            trailing_value = float(trailing.get(metric) or 0)
            if leader_value > 0 and trailing_value < leader_value:
                observations.append(
                    f"{display_label(trailing.get(dimension))} is {fmt(leader_value - trailing_value)} "
                    f"({(leader_value - trailing_value) / leader_value * 100:.1f}%) below the leader."
                )
        if observations:
            lines.extend(["", "### What stands out", "", *observations])

    if is_currency:
        lines.extend([
            "",
            "### Decision context",
            "",
            "Revenue measures sales value, not profitability. Compare margin, units, and order counts "
            "before changing inventory or marketing allocation.",
        ])
    elif not is_time_series:
        lines.extend([
            "",
            "### Scope",
            "",
            f"This compares {metric_label} across the returned results; it does not explain what caused the differences.",
        ])

    return "\n".join(lines)


def storyteller_node(state: AgentState) -> Dict[str, Any]:
    """Execute Storyteller: produce executive insight summary and Recharts config."""
    user_query = state.get("user_query", "")
    query_result = state.get("query_result")
    execution_error = state.get("execution_error")
    validation_error = state.get("validation_error")
    unsupported_reason = state.get("unsupported_reason")

    if unsupported_reason:
        return {
            "insights": f"### Cannot answer from this dataset\n{unsupported_reason}",
            "chart_spec": None, "is_terminal_error": True,
            "current_step": "storyteller", "status_message": "Explained dataset limitation.",
        }

    # 1. Handle persistent failure after max retries
    if execution_error or validation_error or not query_result:
        err = execution_error or validation_error or "Unknown query failure"
        logger.warning(f"[Storyteller] Formulating error recovery narrative for: {err}")
        explanation = (
            "### ⚠️ Query Could Not Be Completed\n"
            f"The autonomous agent was unable to execute this query after multiple reflection cycles.\n\n"
            f"**Error Encountered:**\n`{err}`\n\n"
            "**Suggested Adjustments:**\n"
            "- Check that the requested metrics exist in the Olist schema (e.g. orders, products, sellers, customers).\n"
            "- Clarify date parameters or state/category names."
        )
        return {
            "insights": explanation,
            "chart_spec": None,
            "is_terminal_error": True,
            "current_step": "storyteller",
            "status_message": "Analysis concluded with error recovery explanation.",
        }

    # 2. Query succeeded: formulate narrative and chart spec
    rows = query_result.get("rows", [])
    columns = query_result.get("columns", [])
    sql = state.get("generated_sql", "")

    logger.info(f"[Storyteller] Formulating insights for {len(rows)} records...")

    sample_rows = rows[:12]
    context_str = (
        f"USER QUESTION: {user_query}\n"
        f"EXECUTED SQL: {sql}\n"
        f"COLUMNS: {columns}\n"
        f"SAMPLE DATA ({len(sample_rows)} rows):\n"
        f"{json.dumps(sample_rows, default=str, indent=2)}"
    )

    llm = LLMFactory.get_chat_model()
    messages = [
        SystemMessage(content=STORYTELLER_SYSTEM_PROMPT),
        HumanMessage(content=context_str),
    ]

    try:
        response = llm.invoke(messages)
        content = response.content if isinstance(response.content, str) else str(response.content)
        clean_json = content.strip()
        if clean_json.startswith("```json"):
            clean_json = clean_json.removeprefix("```json").removesuffix("```").strip()
        elif clean_json.startswith("```"):
            clean_json = clean_json.removeprefix("```").removesuffix("```").strip()

        parsed = json.loads(clean_json)
        raw_chart = parsed.get("chart_spec", {})
        chart_spec = normalize_chart_spec(raw_chart, user_query, columns, rows)
    except Exception as exc:
        logger.info(f"[Storyteller] LLM parsing fallback ({exc}). Utilizing rule-based spec.")
        chart_spec = build_fallback_chart_spec(user_query, columns, rows)

    # Ground the narrative in computed comparisons so it adds analysis beyond the chart labels.
    insights = build_analytical_insights(user_query, columns, rows)

    return {
        "insights": insights,
        "chart_spec": chart_spec,
        "is_terminal_error": False,
        "current_step": "storyteller",
        "status_message": "📊 Generated business insights and interactive chart specification.",
    }
