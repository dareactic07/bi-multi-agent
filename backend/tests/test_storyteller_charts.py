"""Chart normalization tests for model outputs that do not match result columns."""

import json
from types import SimpleNamespace

from backend.app.agent.nodes.storyteller import build_analytical_insights, storyteller_node


def test_storyteller_repairs_single_row_chart_and_writes_analysis(monkeypatch):
    class FakeModel:
        def invoke(self, _messages):
            return SimpleNamespace(content=json.dumps({
                "insights": "### Result\n- There are 99,441 orders.",
                "chart_spec": {
                    "chart_type": "bar",
                    "title": "Order Count",
                    "x_axis_key": "order_status",
                    "y_axis_keys": ["count"],
                    "summary": "Total orders",
                },
            }))

    monkeypatch.setattr("backend.app.agent.nodes.storyteller.LLMFactory.get_chat_model", lambda: FakeModel())
    state = {
        "user_query": "How many orders are in the dataset?",
        "generated_sql": "SELECT COUNT(*) AS total_orders FROM orders",
        "query_result": {
            "columns": ["total_orders"],
            "rows": [{"total_orders": 99441}],
            "row_count": 1,
            "execution_time_ms": 10,
        },
    }

    result = storyteller_node(state)

    assert "**Total Orders: 99,441.**" in result["insights"]
    assert "single aggregate result" in result["insights"]
    assert result["chart_spec"]["chart_type"] == "metric_card"
    assert result["chart_spec"]["x_axis_key"] == "total_orders"
    assert result["chart_spec"]["y_axis_keys"] == ["total_orders"]
    assert result["chart_spec"]["data"] == [{"total_orders": 99441}]


def test_revenue_analysis_calculates_lead_and_top_three_share():
    rows = [
        {"category_name": "bed_bath_table", "total_revenue": 490596.92},
        {"category_name": "watches_gifts", "total_revenue": 475610.71},
        {"category_name": "health_beauty", "total_revenue": 473833.00},
        {"category_name": "sports_leisure", "total_revenue": 435674.14},
        {"category_name": "computers_accessories", "total_revenue": 391786.29},
    ]

    insights = build_analytical_insights(
        "What were our top 5 product categories by revenue in 2017?",
        ["category_name", "total_revenue"],
        rows,
    )

    assert "**Bed Bath Table ranked first at $490,596.92 in total revenue.**" in insights
    assert "led Watches Gifts by $14,986.21 (3.2% over the runner-up)" in insights
    assert "The top 3 returned results contribute $1,440,040.63 (63.5% of the returned total)." in insights
    assert "Computers Accessories is $98,810.63 (20.1%) below the leader." in insights
    assert "not profitability" in insights


def test_storyteller_repairs_invalid_multi_row_axes(monkeypatch):
    class FakeModel:
        def invoke(self, _messages):
            return SimpleNamespace(content=json.dumps({
                "insights": "### Result\n- Revenue differs by category.",
                "chart_spec": {
                    "chart_type": "bar",
                    "title": "Revenue by category",
                    "x_axis_key": "nonexistent_dimension",
                    "y_axis_keys": ["not_a_measure"],
                    "summary": "Revenue by category",
                },
            }))

    monkeypatch.setattr("backend.app.agent.nodes.storyteller.LLMFactory.get_chat_model", lambda: FakeModel())
    state = {
        "user_query": "Revenue by category",
        "generated_sql": "SELECT category, SUM(price) AS revenue FROM items GROUP BY category",
        "query_result": {
            "columns": ["category", "revenue"],
            "rows": [
                {"category": "books", "revenue": 125.0},
                {"category": "games", "revenue": 210.0},
            ],
            "row_count": 2,
            "execution_time_ms": 10,
        },
    }

    result = storyteller_node(state)

    assert "**Games ranked first at $210.00 in revenue.**" in result["insights"]
    assert "led Books by $85.00 (68.0% over the runner-up)" in result["insights"]
    assert result["chart_spec"]["chart_type"] == "bar"
    assert result["chart_spec"]["x_axis_key"] == "category"
    assert result["chart_spec"]["y_axis_keys"] == ["revenue"]
