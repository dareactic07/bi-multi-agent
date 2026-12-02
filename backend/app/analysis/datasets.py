"""Local, versioned datasets and DuckDB based profiling."""

import csv
import hashlib
import io
import json
import math
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

WORKSPACE = Path("data/workspace").resolve()
DB_PATH = WORKSPACE / "analysis.sqlite3"
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_ROWS = 250_000
MAX_COLUMNS = 100


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def _connect() -> sqlite3.Connection:
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, factory=_ClosingConnection)
    connection.row_factory = sqlite3.Row
    connection.execute("""CREATE TABLE IF NOT EXISTS datasets (
      id TEXT NOT NULL, version INTEGER NOT NULL, name TEXT NOT NULL, path TEXT NOT NULL,
      fingerprint TEXT NOT NULL, created_at TEXT NOT NULL, columns_json TEXT NOT NULL,
      mappings_json TEXT NOT NULL DEFAULT '{}', profile_json TEXT,
      PRIMARY KEY (id, version))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS investigations (
      id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL, dataset_version INTEGER NOT NULL,
      revision INTEGER NOT NULL, status TEXT NOT NULL, question TEXT NOT NULL,
      plan_json TEXT NOT NULL, result_json TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    connection.execute("""CREATE TABLE IF NOT EXISTS analysis_runs (
      id TEXT PRIMARY KEY, investigation_id TEXT NOT NULL, status TEXT NOT NULL,
      result_json TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    connection.execute("""CREATE TABLE IF NOT EXISTS dataset_sources (
      source_key TEXT PRIMARY KEY, dataset_id TEXT NOT NULL)""")
    return connection


def _detect_delimiter(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
    except csv.Error:
        return ","


def register_csv(filename: str, content: bytes) -> dict[str, Any]:
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError("CSV exceeds the 100 MiB upload limit.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Upload must be UTF-8 encoded CSV.") from exc
    delimiter = _detect_delimiter(text[:65536])
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        headers = next(reader, None)
    except csv.Error as exc:
        raise ValueError(f"CSV header is malformed: {exc}") from exc
    if not headers or len(headers) > MAX_COLUMNS:
        raise ValueError(f"CSV must contain 1–{MAX_COLUMNS} header columns.")
    if any(not str(name).strip() for name in headers):
        raise ValueError("CSV headers cannot be empty.")
    if len({str(name).strip().casefold() for name in headers}) != len(headers):
        raise ValueError("CSV headers must be unique, ignoring case.")
    count = 0
    try:
        for row in reader:
            if len(row) != len(headers):
                raise ValueError(f"Malformed CSV row {count + 2}: expected {len(headers)} fields, found {len(row)}.")
            count += 1
            if count > MAX_ROWS:
                raise ValueError(f"CSV exceeds the {MAX_ROWS:,} row limit.")
    except csv.Error as exc:
        raise ValueError(f"CSV contains a malformed row: {exc}") from exc
    if not count:
        raise ValueError("CSV contains a header but no data rows.")

    dataset_id = str(uuid.uuid4())
    fingerprint = hashlib.sha256(content).hexdigest()
    directory = WORKSPACE / "datasets" / dataset_id / "v1"
    directory.mkdir(parents=True, exist_ok=False)
    path = directory / "source.csv"
    path.write_bytes(content)
    columns = [{"id": f"c{i + 1:03d}", "name": str(name).strip()} for i, name in enumerate(headers)]
    name = Path(filename).stem[:120] or "Uploaded dataset"
    created = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO datasets(id,version,name,path,fingerprint,created_at,columns_json) VALUES(?,?,?,?,?,?,?)",
            (dataset_id, 1, name, str(path), fingerprint, created, json.dumps(columns)),
        )
    return {"id": dataset_id, "version": 1, "name": name, "rows": count, "columns": columns, "fingerprint": fingerprint}


def refresh_olist_snapshot() -> dict[str, Any]:
    """Materialize the seeded Olist tables into an immutable one-row-per-order CSV snapshot."""
    from backend.app.db.duckdb_client import get_duckdb_manager

    columns = [
        ("c001", "order_id"), ("c002", "customer_unique_id"), ("c003", "order_status"),
        ("c004", "purchase_timestamp"), ("c005", "actual_delivery_date"),
        ("c006", "estimated_delivery_date"), ("c007", "review_score"),
        ("c008", "review_created_at"), ("c009", "review_answered_at"),
        ("c010", "review_id"), ("c011", "review_count"), ("c012", "item_count"),
        ("c013", "merchandise_value_brl"), ("c014", "freight_value_brl"),
        ("c015", "category"), ("c016", "customer_state"),
    ]
    query = """WITH review_ranked AS (
        SELECT review_id, order_id, review_score, review_creation_date, review_answer_timestamp,
          row_number() OVER (PARTITION BY order_id ORDER BY review_answer_timestamp DESC NULLS LAST,
            review_creation_date DESC NULLS LAST, review_id DESC) AS review_rank,
          count(*) OVER (PARTITION BY order_id) AS review_count
        FROM order_reviews
      ), item_rollup AS (
        SELECT oi.order_id, count(*) AS item_count, sum(oi.price) AS merchandise_value_brl,
          sum(oi.freight_value) AS freight_value_brl,
          CASE WHEN count(DISTINCT p.category_name) = 0 THEN 'Unknown'
            WHEN count(DISTINCT p.category_name) = 1 THEN min(p.category_name)
            ELSE 'Multiple categories' END AS category
        FROM order_items oi LEFT JOIN products p ON p.product_id=oi.product_id GROUP BY oi.order_id
      )
      SELECT o.order_id, c.customer_unique_id, o.order_status, o.purchase_timestamp,
        o.delivered_customer_date AS actual_delivery_date, o.estimated_delivery_date,
        rr.review_score, rr.review_creation_date AS review_created_at,
        rr.review_answer_timestamp AS review_answered_at, rr.review_id,
        coalesce(rr.review_count, 0) AS review_count, coalesce(ir.item_count, 0) AS item_count,
        ir.merchandise_value_brl, ir.freight_value_brl, coalesce(ir.category, 'Unknown') AS category,
        c.state AS customer_state
      FROM orders o LEFT JOIN customers c ON c.customer_id=o.customer_id
      LEFT JOIN review_ranked rr ON rr.order_id=o.order_id AND rr.review_rank=1
      LEFT JOIN item_rollup ir ON ir.order_id=o.order_id"""

    with _connect() as conn:
        source = conn.execute("SELECT dataset_id FROM dataset_sources WHERE source_key='olist' ").fetchone()
        dataset_id = source["dataset_id"] if source else str(uuid.uuid4())
        latest = conn.execute("SELECT max(version) AS version FROM datasets WHERE id=?", (dataset_id,)).fetchone()
        version = int(latest["version"] or 0) + 1
    directory = WORKSPACE / "datasets" / dataset_id / f"v{version}"
    directory.mkdir(parents=True, exist_ok=False)
    path = directory / "source.csv"
    manager = get_duckdb_manager()
    escaped_path = str(path).replace("'", "''")
    try:
        manager.connection.execute(f"COPY ({query}) TO '{escaped_path}' (FORMAT CSV, HEADER, DELIMITER ',')")
        row_count = manager.connection.execute("SELECT count(*) FROM orders").fetchone()[0]
    except Exception:
        path.unlink(missing_ok=True)
        directory.rmdir()
        raise
    fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()
    created = datetime.now(timezone.utc).isoformat()
    column_records = [{"id": cid, "name": name} for cid, name in columns]
    default_mappings = {"order_id": "c001", "customer_id": "c002", "actual_delivery": "c005",
                        "estimated_delivery": "c006", "review_score": "c007", "review_created_at": "c008",
                        "review_answered_at": "c009", "review_id": "c010", "purchase_timestamp": "c004"}
    with _connect() as conn:
        conn.execute("INSERT INTO datasets(id,version,name,path,fingerprint,created_at,columns_json,mappings_json) VALUES(?,?,?,?,?,?,?,?)",
                     (dataset_id, version, "Olist Delivery & Review Snapshot", str(path), fingerprint, created,
                      json.dumps(column_records), json.dumps(default_mappings)))
        conn.execute("INSERT OR REPLACE INTO dataset_sources(source_key,dataset_id) VALUES('olist',?)", (dataset_id,))
    return {"id": dataset_id, "version": version, "name": "Olist Delivery & Review Snapshot",
            "rows": int(row_count), "columns": column_records, "mappings": default_mappings,
            "fingerprint": fingerprint}


def list_datasets() -> list[dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute("""SELECT d.* FROM datasets d WHERE d.version=(
            SELECT max(latest.version) FROM datasets latest WHERE latest.id=d.id)
            ORDER BY d.created_at DESC""").fetchall()
    return [{"id": row["id"], "version": row["version"], "name": row["name"],
             "created_at": row["created_at"], "columns": json.loads(row["columns_json"]),
             "profiled": bool(row["profile_json"])} for row in rows]


def get_dataset(dataset_id: str, version: int | None = None) -> dict[str, Any]:
    with _connect() as conn:
        row = (conn.execute("SELECT * FROM datasets WHERE id=? AND version=?", (dataset_id, version)).fetchone()
               if version is not None else conn.execute("SELECT * FROM datasets WHERE id=? ORDER BY version DESC LIMIT 1", (dataset_id,)).fetchone())
    if row is None:
        raise KeyError("Dataset was not found.")
    return dict(row)


def save_mappings(dataset_id: str, mappings: dict[str, str], version: int | None = None) -> dict[str, Any]:
    dataset = get_dataset(dataset_id, version)
    valid_ids = {column["id"] for column in json.loads(dataset["columns_json"])}
    if any(value not in valid_ids for value in mappings.values()):
        raise ValueError("Mappings must refer to column IDs in this dataset version.")
    next_version = dataset["version"] + 1
    with _connect() as conn:
        conn.execute("INSERT INTO datasets(id,version,name,path,fingerprint,created_at,columns_json,mappings_json) VALUES(?,?,?,?,?,?,?,?)",
                     (dataset_id, next_version, dataset["name"], dataset["path"], dataset["fingerprint"],
                      datetime.now(timezone.utc).isoformat(), dataset["columns_json"], json.dumps(mappings)))
    return {"id": dataset_id, "version": next_version, "mappings": mappings}


def profile_dataset(dataset_id: str, version: int | None = None) -> dict[str, Any]:
    dataset = get_dataset(dataset_id, version)
    headers = json.loads(dataset["columns_json"])
    con = duckdb.connect()
    try:
        rel = con.read_csv(dataset["path"], all_varchar=True, sample_size=-1)
        rel.create_view("source")
        aggregates = ["count(*) AS row_count"]
        aliases: dict[str, tuple[int, ...]] = {}
        for index, column in enumerate(headers):
            name = column["name"].replace('"', '""')
            prefix = f"c{index}_"
            num = f'try_cast(nullif(trim("{name}"), \'\') AS DOUBLE)'
            date = f'try_cast(nullif(trim("{name}"), \'\') AS TIMESTAMP)'
            start = len(aggregates)
            aggregates.extend([
                f'count(*) FILTER (WHERE "{name}" IS NULL OR trim("{name}") = \'\') AS {prefix}missing',
                f'approx_count_distinct("{name}") AS {prefix}distinct',
                f'min("{name}") AS {prefix}raw_min', f'max("{name}") AS {prefix}raw_max',
                f'count({num}) AS {prefix}numeric_count', f'min({num}) AS {prefix}numeric_min',
                f'quantile_cont({num}, 0.5) AS {prefix}numeric_median', f'avg({num}) AS {prefix}numeric_mean',
                f'max({num}) AS {prefix}numeric_max', f'min({date}) AS {prefix}date_min',
                f'max({date}) AS {prefix}date_max',
            ])
            aliases[column["id"]] = tuple(range(start, len(aggregates)))
        aggregate_values = con.execute("SELECT " + ", ".join(aggregates) + " FROM source").fetchone()
        row_count = int(aggregate_values[0])
        profile = []
        for column in headers:
            ident = column["id"]
            stats = [aggregate_values[position] for position in aliases[ident]]
            profile.append({"column_id": ident, "name": column["name"], "missing_count": int(stats[0]),
                            "missing_percent": round(100 * stats[0] / row_count, 2) if row_count else 0,
                            "approx_distinct": int(stats[1]), "numeric_parse_count": int(stats[4]),
                            "raw_min_value": stats[2], "raw_max_value": stats[3],
                            "numeric_min": stats[5], "numeric_median": stats[6],
                            "numeric_mean": stats[7], "numeric_max": stats[8],
                            "date_min": stats[9], "date_max": stats[10]})
        result = {"dataset_id": dataset_id, "version": dataset["version"], "rows": row_count,
                  "columns": profile, "fingerprint": dataset["fingerprint"]}
    finally:
        con.close()
    with _connect() as conn:
        conn.execute("UPDATE datasets SET profile_json=? WHERE id=? AND version=?",
                     (json.dumps(result, default=str), dataset_id, dataset["version"]))
    return result


def low_review_investigation(dataset_id: str, mappings: dict[str, str], threshold: int = 2,
                             enabled_tools: list[str] | None = None,
                             segments: list[str] | None = None) -> dict[str, Any]:
    """Compute delivery/review associations from registered columns with exact SQL aggregates."""
    if not 1 <= threshold <= 4:
        raise ValueError("Low review threshold must be from 1 through 4.")
    dataset = get_dataset(dataset_id)
    columns = {column["id"]: column["name"] for column in json.loads(dataset["columns_json"])}
    required = ("order_id", "actual_delivery", "estimated_delivery", "review_score")
    if any(key not in mappings for key in required):
        raise ValueError("Map order_id, actual_delivery, estimated_delivery, and review_score first.")
    if any(mappings[key] not in columns for key in required):
        raise ValueError("Required mappings must use valid columns from this dataset.")
    # Physical CSV headers are referred to only through known, registered IDs.
    def quoted(key: str) -> str:
        return '"' + columns[mappings[key]].replace('"', '""') + '"'
    order, actual, estimated, score = [quoted(key) for key in required]
    purchase = quoted("purchase_timestamp") if mappings.get("purchase_timestamp") in columns else actual
    purchase_field = f"try_cast(nullif(trim({purchase}), '') AS TIMESTAMP) AS purchase_timestamp"
    customer = quoted("customer_id") if mappings.get("customer_id") in columns else "NULL"
    answered = quoted("review_answered_at") if mappings.get("review_answered_at") in columns else None
    review_created = quoted("review_created_at") if mappings.get("review_created_at") in columns else None
    review_id = quoted("review_id") if mappings.get("review_id") in columns else None
    review_order = ", ".join(
        [f"{alias} DESC NULLS LAST" for alias, expr in (("review_answered", answered), ("review_created", review_created)) if expr]
        + (["review_id DESC NULLS LAST"] if review_id else ["source_row"])
    )
    review_field_expressions = []
    if answered:
        review_field_expressions.append(f"try_cast(nullif(trim({answered}), '') AS TIMESTAMP) AS review_answered")
    if review_created:
        review_field_expressions.append(f"try_cast(nullif(trim({review_created}), '') AS TIMESTAMP) AS review_created")
    if review_id:
        review_field_expressions.append(f"trim({review_id}) AS review_id")
    review_fields = ", ".join(review_field_expressions)
    review_fields = (", " + review_fields) if review_fields else ""
    con = duckdb.connect()
    try:
        con.read_csv(dataset["path"], all_varchar=True, sample_size=-1).create_view("csv_source")
        con.execute("CREATE TEMP TABLE source AS SELECT * FROM csv_source")
        query = f"""WITH parsed AS (
          SELECT row_number() OVER () AS source_row, trim({order}) AS order_id,
            try_cast(nullif(trim({actual}), '') AS TIMESTAMP) AS actual,
            try_cast(nullif(trim({estimated}), '') AS TIMESTAMP) AS estimated,
            try_cast(nullif(trim({score}), '') AS INTEGER) AS score,
            nullif(trim({customer}), '') AS customer_id, {purchase_field}{review_fields}
          FROM source
        ), latest AS (
          SELECT * FROM parsed WHERE order_id IS NOT NULL AND order_id <> ''
          QUALIFY row_number() OVER (PARTITION BY order_id ORDER BY {review_order}) = 1
        ), cohort AS (
          SELECT order_id, actual, estimated, score, customer_id,
            (CAST(actual AS DATE) - CAST(estimated AS DATE)) AS delay_days
          FROM latest WHERE actual IS NOT NULL AND estimated IS NOT NULL AND score BETWEEN 1 AND 5
        ), groups AS (
          SELECT CASE WHEN delay_days > 0 THEN 'late' ELSE 'on_time_or_early' END AS delivery_group,
            count(*) AS n, count(*) FILTER (WHERE score <= ?) AS low_reviews,
            avg(CASE WHEN score <= ? THEN 1.0 ELSE 0.0 END) AS low_review_rate
          FROM cohort GROUP BY 1
        ) SELECT delivery_group, n, low_reviews, low_review_rate FROM groups ORDER BY delivery_group"""
        grouped = con.execute(query, [threshold, threshold]).fetchall()
        quality = con.execute(f"""WITH raw AS (SELECT trim({order}) AS oid,
           try_cast(nullif(trim({actual}), '') AS TIMESTAMP) AS a,
           try_cast(nullif(trim({estimated}), '') AS TIMESTAMP) AS e,
           try_cast(nullif(trim({score}), '') AS INTEGER) AS s FROM source)
           SELECT count(*) AS total, count(*) FILTER (WHERE oid IS NULL OR oid='') AS missing_order,
           count(*) FILTER (WHERE a IS NULL) AS missing_actual,
           count(*) FILTER (WHERE e IS NULL) AS missing_estimated,
           count(*) FILTER (WHERE s IS NULL OR s NOT BETWEEN 1 AND 5) AS invalid_score FROM raw""").fetchone()
        groups = [{"group": row[0], "n": int(row[1]), "low_reviews": int(row[2]), "low_review_rate": float(row[3])} for row in grouped]
        by_group = {row["group"]: row for row in groups}
        late, on_time = by_group.get("late"), by_group.get("on_time_or_early")
        requested = set(enabled_tools or [])
        comparison = None
        if "late_review_comparison" in requested and late and on_time:
            inferential = {"late": late, "on_time_or_early": on_time}
            independence_note = "Orders are treated as independent because no customer ID was mapped."
            if mappings.get("customer_id") in columns:
                customer_rows = con.execute(f"""WITH parsed AS (
                    SELECT row_number() OVER () source_row, trim({order}) order_id,
                      try_cast(nullif(trim({actual}), '') AS TIMESTAMP) actual,
                      try_cast(nullif(trim({estimated}), '') AS TIMESTAMP) estimated,
                      try_cast(nullif(trim({score}), '') AS INTEGER) score,
                      nullif(trim({customer}), '') customer_id, {purchase_field}{review_fields} FROM source
                  ), latest AS (
                    SELECT * FROM parsed WHERE order_id<>''
                    QUALIFY row_number() OVER (PARTITION BY order_id ORDER BY {review_order})=1
                  ), customer_cohort AS (
                    SELECT order_id, actual, estimated, score, customer_id, purchase_timestamp,
                      CAST(actual AS DATE)-CAST(estimated AS DATE) delay_days FROM latest
                    WHERE order_id<>'' AND customer_id IS NOT NULL AND actual IS NOT NULL AND estimated IS NOT NULL AND score BETWEEN 1 AND 5
                  ), first_order AS (
                    SELECT * FROM customer_cohort QUALIFY row_number() OVER (PARTITION BY customer_id ORDER BY purchase_timestamp NULLS LAST, order_id)=1
                  ) SELECT CASE WHEN delay_days>0 THEN 'late' ELSE 'on_time_or_early' END grp,
                    count(*) n, count(*) FILTER (WHERE score<=?) low_reviews,
                    avg(CASE WHEN score<=? THEN 1.0 ELSE 0.0 END) rate
                    FROM first_order GROUP BY 1""", [threshold, threshold]).fetchall()
                inferential = {r[0]: {"n": int(r[1]), "low_reviews": int(r[2]), "low_review_rate": float(r[3])} for r in customer_rows}
                independence_note = "For inferential tests, only each customer's earliest eligible order was used. Descriptive rates include all eligible orders."
            test_late = inferential.get("late")
            test_on_time = inferential.get("on_time_or_early")
            diff = late["low_review_rate"] - on_time["low_review_rate"]
            # Wilson interval for each proportion; Newcombe interval for their difference.
            def wilson(successes: int, total: int) -> tuple[float, float]:
                z = 1.959963984540054
                p = successes / total
                d = 1 + z*z/total
                center = (p + z*z/(2*total))/d
                margin = z*math.sqrt(p*(1-p)/total + z*z/(4*total*total))/d
                return center-margin, center+margin
            li = wilson(test_late["low_reviews"], test_late["n"]) if test_late else (0.0, 1.0)
            oi = wilson(test_on_time["low_reviews"], test_on_time["n"]) if test_on_time else (0.0, 1.0)
            lower = li[0] - oi[1]
            upper = li[1] - oi[0]
            from scipy.stats import fisher_exact
            table = [[test_late["low_reviews"], test_late["n"]-test_late["low_reviews"]],
                     [test_on_time["low_reviews"], test_on_time["n"]-test_on_time["low_reviews"]]] if test_late and test_on_time else [[0,0],[0,0]]
            group_n_met = bool(test_late and test_on_time and min(test_late["n"], test_on_time["n"]) >= 30)
            test_diff = test_late["low_review_rate"] - test_on_time["low_review_rate"] if test_late and test_on_time else None
            comparison = {"risk_difference": diff, "risk_difference_percentage_points": diff*100,
                          "descriptive_groups": {"late": {"n": late["n"], "low_reviews": late["low_reviews"],
                                                             "low_review_rate": late["low_review_rate"]},
                                                 "on_time_or_early": {"n": on_time["n"], "low_reviews": on_time["low_reviews"],
                                                                       "low_review_rate": on_time["low_review_rate"]}},
                          "inferential_risk_difference": test_diff,
                          "inferential_risk_difference_percentage_points": test_diff*100 if test_diff is not None else None,
                          "inferential_group_counts": {"late": test_late["n"] if test_late else 0,
                                                       "on_time_or_early": test_on_time["n"] if test_on_time else 0},
                          "confidence_interval_95": [lower, upper] if group_n_met else None,
                          "p_value": float(fisher_exact(table, alternative="two-sided")[1]) if group_n_met else None,
                          "test": "two-sided Fisher exact" if group_n_met else None,
                          "status": "ok" if group_n_met else "insufficient_data", "minimum_group_n_met": group_n_met,
                          "independence_note": independence_note}
        review_rule = "latest answer timestamp, then review creation timestamp and review ID" if answered or review_created or review_id else "first source row per order"
        result = {"dataset_id": dataset_id, "dataset_version": dataset["version"], "low_review_threshold": threshold,
                  "order_grain": "one selected row per order",
                  "review_selection_rule": review_rule,
                  "delay_definition": "calendar days: actual delivery date minus estimated delivery date; zero or less is on-time/early",
                  "interpretation": "Observational association; this result does not establish causation."}
        if "cohort_overview" in requested:
            result["quality"] = {"rows": int(quality[0]), "missing_order_id": int(quality[1]),
                                 "missing_actual_delivery": int(quality[2]), "missing_estimated_delivery": int(quality[3]),
                                 "invalid_review_score": int(quality[4])}
            result["groups"] = groups
        if "late_review_comparison" in requested:
            result["comparison"] = comparison
        if comparison and not comparison["minimum_group_n_met"]:
            result["warning"] = "Each group needs at least 30 observations for inferential interpretation."
        if "delay_bands" in requested:
            rows = con.execute(f"""WITH base AS (SELECT row_number() OVER () source_row, trim({order}) oid,
                try_cast(nullif(trim({actual}), '') AS TIMESTAMP) a,
                try_cast(nullif(trim({estimated}), '') AS TIMESTAMP) e,
                try_cast(nullif(trim({score}), '') AS INTEGER) s{review_fields} FROM source),
              latest AS (SELECT * FROM base WHERE oid IS NOT NULL AND oid<>''
                QUALIFY row_number() OVER (PARTITION BY oid ORDER BY {review_order})=1),
              cohort AS (SELECT CAST(a AS DATE)-CAST(e AS DATE) d,s FROM latest WHERE a IS NOT NULL AND e IS NOT NULL AND s BETWEEN 1 AND 5)
              SELECT CASE WHEN d<=0 THEN 'on_time_or_early' WHEN d<=3 THEN '1_3_days_late' WHEN d<=7 THEN '4_7_days_late' ELSE '8_plus_days_late' END band,
              count(*) n,count(*) FILTER (WHERE s<=?) low_reviews,avg(CASE WHEN s<=? THEN 1.0 ELSE 0.0 END) rate
              FROM cohort GROUP BY band ORDER BY band""", [threshold, threshold]).fetchall()
            result["delay_bands"] = [{"band": r[0], "n": int(r[1]), "low_reviews": int(r[2]),
                                      "low_review_rate": float(r[3]), "inferential_status": "descriptive"} for r in rows]
        if "delay_review_association" in requested:
            has_customer = mappings.get("customer_id") in columns
            customer_expression = f", nullif(trim({customer}), '') customer_id" if has_customer else ""
            customer_select = ", customer_id" if has_customer else ""
            customer_dedupe = "WHERE customer_id IS NOT NULL QUALIFY row_number() OVER (PARTITION BY customer_id ORDER BY purchase_timestamp NULLS LAST, oid)=1" if has_customer else ""
            values = con.execute(f"""WITH base AS (SELECT row_number() OVER () source_row, trim({order}) oid,
                try_cast(nullif(trim({actual}), '') AS TIMESTAMP) a,
                try_cast(nullif(trim({estimated}), '') AS TIMESTAMP) e,
                try_cast(nullif(trim({score}), '') AS INTEGER) s, {purchase_field}{customer_expression}{review_fields} FROM source),
              latest AS (SELECT * FROM base WHERE oid IS NOT NULL AND oid<>''
                QUALIFY row_number() OVER (PARTITION BY oid ORDER BY {review_order})=1),
              cohort AS (SELECT oid, a, purchase_timestamp, CAST(a AS DATE)-CAST(e AS DATE) delay_days, s{customer_select}
                FROM latest WHERE a IS NOT NULL AND e IS NOT NULL AND s BETWEEN 1 AND 5)
              SELECT delay_days,s FROM cohort {customer_dedupe}""").fetchall()
            if len(values) >= 30 and len({r[0] for r in values}) > 1 and len({r[1] for r in values}) > 1:
                from scipy.stats import spearmanr
                corr = spearmanr([r[0] for r in values], [r[1] for r in values])
                result["delay_review_association"] = {"method": "Spearman rank correlation", "n": len(values),
                    "coefficient": float(corr.statistic), "p_value": float(corr.pvalue), "status": "exploratory",
                    "independence_note": "one earliest eligible order per customer" if has_customer else "orders assumed independent"}
            else:
                result["delay_review_association"] = {"n": len(values), "status": "insufficient_data"}
        if "segment_comparison" in requested:
            selected_segments = [segment for segment in (segments or []) if segment in columns]
            segment_results = []
            for segment_id in selected_segments[:2]:
                segment_column = '"' + columns[segment_id].replace('"', '""') + '"'
                segment_cte = f"""WITH base AS (
                    SELECT row_number() OVER () source_row, trim({segment_column}) AS segment,
                      try_cast(nullif(trim({actual}), '') AS TIMESTAMP) AS a,
                      try_cast(nullif(trim({estimated}), '') AS TIMESTAMP) AS e,
                      {purchase_field},
                      try_cast(nullif(trim({score}), '') AS INTEGER) AS s,
                      trim({order}) AS oid, nullif(trim({customer}), '') AS customer_id{review_fields} FROM source
                  ), latest AS (
                    SELECT * FROM base WHERE oid IS NOT NULL AND oid<>''
                      QUALIFY row_number() OVER (PARTITION BY oid ORDER BY {review_order})=1
                  ), cohort AS (
                    SELECT segment, s, a, purchase_timestamp, oid, customer_id FROM latest
                    WHERE segment IS NOT NULL AND segment<>'' AND a IS NOT NULL AND e IS NOT NULL AND s BETWEEN 1 AND 5
                  ) """
                rows = con.execute(segment_cte + """SELECT segment, count(*) n, count(*) FILTER (WHERE s<=?) low_reviews
                    FROM cohort GROUP BY segment ORDER BY n DESC, segment LIMIT 10""", [threshold]).fetchall()
                if mappings.get("customer_id") in columns:
                    infer_rows = con.execute(segment_cte + f""" , customer_cohort AS (
                        SELECT * FROM cohort WHERE customer_id IS NOT NULL
                        QUALIFY row_number() OVER (PARTITION BY customer_id ORDER BY purchase_timestamp NULLS LAST, oid)=1
                      ) SELECT segment, count(*) n, count(*) FILTER (WHERE s<=?) low_reviews
                        FROM customer_cohort GROUP BY segment""", [threshold]).fetchall()
                    independence = "earliest eligible order per customer"
                else:
                    infer_rows = con.execute(segment_cte + """SELECT segment, count(*) n, count(*) FILTER (WHERE s<=?) low_reviews
                        FROM cohort GROUP BY segment""", [threshold]).fetchall()
                    independence = "orders assumed independent"
                infer_by_value = {row[0]: (int(row[1]), int(row[2])) for row in infer_rows}
                total = sum(int(row[1]) for row in rows)
                values = []
                for value, n, low_count in rows:
                    values.append({"value": value, "n": int(n), "low_reviews": int(low_count),
                                   "low_review_rate": int(low_count) / int(n) if n else None})
                all_n = sum(n for n, _ in infer_by_value.values())
                all_low = sum(low for _, low in infer_by_value.values())
                p_values: list[tuple[int, float]] = []
                from scipy.stats import fisher_exact
                for index, (value, _, _) in enumerate(rows):
                    group_n, group_low = infer_by_value.get(value, (0, 0))
                    rest_n, rest_low = all_n - group_n, all_low - group_low
                    entry = values[index]
                    entry["inferential_n"] = group_n
                    entry["comparison_n"] = rest_n
                    if group_n >= 30 and rest_n >= 30:
                        entry["inferential_risk_difference"] = group_low / group_n - rest_low / rest_n
                        p_value = float(fisher_exact([[group_low, group_n-group_low],
                                                      [rest_low, rest_n-rest_low]], alternative="two-sided")[1])
                        entry["p_value"] = p_value
                        p_values.append((index, p_value))
                    else:
                        entry["inferential_status"] = "insufficient_data"
                # Benjamini-Hochberg correction within this selected segment dimension.
                ordered_p = sorted(p_values, key=lambda item: item[1])
                q_values: dict[int, float] = {}
                running = 1.0
                for rank_index in range(len(ordered_p)-1, -1, -1):
                    original_index, p_value = ordered_p[rank_index]
                    running = min(running, p_value * len(ordered_p) / (rank_index + 1))
                    q_values[original_index] = running
                for index, q_value in q_values.items():
                    values[index]["q_value_bh"] = q_value
                    values[index]["inferential_status"] = "ok"
                segment_results.append({"column_id": segment_id, "segments_selected_by_size": True,
                                        "total_selected_rows": total, "inferential_independence": independence,
                                        "values": values})
            result["segment_comparison"] = {"dimensions": segment_results,
                "selection_rule": "Top 10 segments by eligible row count, chosen before comparing review outcomes.",
                "multiple_testing": "Benjamini-Hochberg q-values are calculated within each selected dimension.",
                "comparison": "Each selected segment is compared with all remaining eligible rows/customers."}
    finally:
        con.close()
    return result
