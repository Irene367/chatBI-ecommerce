"""Build or verify the MVP gold data independently of the ChatBI backend."""

import argparse
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from hashlib import file_digest
import json
from pathlib import Path

import duckdb


HERE = Path(__file__).resolve().parent
PENNY = Decimal("0.01")

SCOPED = """
WITH scope AS (
    SELECT CAST(? AS DATE) AS start_date, CAST(? AS DATE) AS end_date,
           CAST(? AS VARCHAR) AS selected_country, CAST(? AS VARCHAR) AS selected_sku
),
matched AS (
    SELECT f.*, CAST(f.amount AS DECIMAL(24, 6)) AS amount_precise
    FROM fact_sales f
    CROSS JOIN scope s
    WHERE f.invoice_date >= s.start_date AND f.invoice_date < s.end_date
      AND (s.selected_country IS NULL OR f.country = s.selected_country)
      AND (s.selected_sku IS NULL OR f.stock_code = s.selected_sku)
)
"""

AGGREGATES = """
count(*) AS row_count,
coalesce(sum(amount_precise) FILTER (WHERE line_type = 'sale'), 0) AS gross,
-coalesce(sum(amount_precise) FILTER (WHERE line_type = 'return'), 0) AS returns,
count(DISTINCT invoice) FILTER (WHERE line_type = 'sale') AS orders
"""

METRICS = {
    "gross_sales": "gross",
    "return_deduction": "returns",
    "net_sales": "net",
    "sales_orders": "orders",
}


def shift_month(first_day, offset):
    year, month_index = divmod(first_day.year * 12 + first_day.month - 1 + offset, 12)
    return date(year, month_index + 1, 1)


def money(value):
    rounded = Decimal(value).quantize(PENNY, rounding=ROUND_HALF_UP)
    return format(Decimal("0.00") if rounded.is_zero() else rounded, ".2f")


def scoped_rows(connection, sql, context, start, end, args=()):
    params = [start, end, context["country"], context["sku"], *args]
    query = connection.execute(SCOPED + sql, params)
    columns = [field[0] for field in query.description]
    return [dict(zip(columns, row, strict=True)) for row in query.fetchall()]


def month_values(connection, context, start):
    [row] = scoped_rows(
        connection, f"SELECT {AGGREGATES} FROM matched", context, start, shift_month(start, 1)
    )
    row["net"] = row["gross"] - row["returns"]
    return row


def metric_value(row, metric):
    value = row[METRICS[metric]]
    return value if metric == "sales_orders" else money(value)


def build_result(connection, expected):
    reference = expected["reference"]
    kind = reference["kind"]
    if kind == "sku_candidates":
        rows = connection.execute(
            """
            SELECT stock_code FROM dim_product
            WHERE upper(trim(description)) = upper(trim(?))
            ORDER BY stock_code
            """,
            [reference["name"]],
        ).fetchall()
        if len(rows) < 2:
            raise ValueError(f"Expected an ambiguous SKU name: {reference['name']}")
        return {"candidate_skus": [row[0] for row in rows]}

    context = expected["context"]
    current = date.fromisoformat(context["month"] + "-01")
    previous = shift_month(current, -1)
    following = shift_month(current, 1)

    if kind in {"metric", "no_records"}:
        result = month_values(connection, context, current)
        no_records = result["row_count"] == 0
        if no_records != (kind == "no_records"):
            raise ValueError(f"Fixture has the wrong row availability: {context}")
        if no_records:
            return {"row_count": 0}
        metric = reference["metric"]
        return {"metric": metric, "value": metric_value(result, metric), "row_count": result["row_count"]}

    if kind == "trend":
        start = max(date(2009, 12, 1), shift_month(current, -5))
        series = []
        while start <= current:
            result = month_values(connection, context, start)
            series.append({"month": start.isoformat()[:7], "value": metric_value(result, reference["metric"])})
            start = shift_month(start, 1)
        return {"metric": reference["metric"], "series": series}

    if kind in {"comparison", "breakdown", "dashboard"}:
        later = month_values(connection, context, current)
        earlier = month_values(connection, context, previous)
        if not later["row_count"] and not earlier["row_count"]:
            raise ValueError(f"Comparison fixture has no records in either month: {context}")
        if kind == "comparison":
            metric = reference["metric"]
            before_value = earlier[METRICS[metric]]
            after_value = later[METRICS[metric]]
            delta = after_value - before_value
            return {
                "metric": metric,
                "previous": metric_value(earlier, metric),
                "current": metric_value(later, metric),
                "delta": delta if metric == "sales_orders" else money(delta),
                "has_percentage_base": before_value != 0,
            }
        metrics = tuple(METRICS) if kind == "dashboard" else ("gross_sales", "return_deduction", "net_sales")
        return {
            "previous_month": previous.isoformat()[:7],
            "previous": {metric: metric_value(earlier, metric) for metric in metrics},
            "current": {metric: metric_value(later, metric) for metric in metrics},
            "gross_delta": money(later["gross"] - earlier["gross"]),
            "return_delta": money(later["returns"] - earlier["returns"]),
            "return_impact": money(earlier["returns"] - later["returns"]),
            "net_delta": money(later["net"] - earlier["net"]),
            **({"orders_delta": later["orders"] - earlier["orders"]} if kind == "dashboard" else {}),
        }

    if kind == "ranking":
        columns = {"sku": "stock_code", "country": "country"}
        dimension = columns[reference["by"]]
        rows = scoped_rows(
            connection,
            f"""
            , period_totals AS (
                SELECT {dimension} AS key,
                    coalesce(sum(amount_precise) FILTER (WHERE invoice_date < ?), 0) AS previous,
                    coalesce(sum(amount_precise) FILTER (WHERE invoice_date >= ?), 0) AS current
                FROM matched
                GROUP BY {dimension}
            )
            SELECT key, previous, current, current - previous AS delta
            FROM period_totals
            WHERE current - previous < 0
            ORDER BY delta, key
            LIMIT 5
            """,
            context, previous, following, (current, current),
        )
        return {
            "by": reference["by"],
            "rows": [
                {"key": row["key"], **{name: money(row[name]) for name in ("previous", "current", "delta")}}
                for row in rows
            ],
        }

    if kind == "detail":
        month = current if reference["period"] == "current" else previous
        line_type = reference["line_type"]
        [summary] = scoped_rows(
            connection,
            """
            SELECT count(*) AS row_count, coalesce(sum(amount_precise), 0) AS signed_total
            FROM matched WHERE line_type = ?
            """,
            context, month, shift_month(month, 1), (line_type,),
        )
        sample = scoped_rows(
            connection,
            """
            SELECT invoice, invoice_date, stock_code AS sku, country, quantity, unit_price, amount, line_type
            FROM matched WHERE line_type = ?
            ORDER BY invoice_date DESC, invoice, sku, line_id
            LIMIT 3
            """,
            context, month, shift_month(month, 1), (line_type,),
        )
        for row in sample:
            row["invoice_date"] = row["invoice_date"].isoformat()
            row["unit_price"] = str(row["unit_price"])
            row["amount"] = money(row["amount"])
        return {
            "month": month.isoformat()[:7], "line_type": line_type, "row_count": summary["row_count"],
            "signed_total": money(summary["signed_total"]),
            "display_total": money(-summary["signed_total"] if line_type == "return" else summary["signed_total"]),
            "audit_sample": sample,
        }

    raise ValueError(f"Unknown reference kind: {kind}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True, type=Path, help="Root of the pinned Retail source checkout")
    parser.add_argument("--check", action="store_true", help="Compare computed answers to gold.json without modifying it")
    args = parser.parse_args()

    manifest = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    snapshot = manifest["source"]
    data = args.upstream / snapshot["parquet"]
    with data.open("rb") as file:
        actual_sha256 = file_digest(file, "sha256").hexdigest()
    if actual_sha256 != snapshot["sha256"]:
        raise SystemExit(f"Unexpected source data SHA-256: {actual_sha256}")

    gold = {"version": manifest["version"], "source": snapshot, "results": {}}
    with duckdb.connect() as connection:
        connection.execute("CREATE TABLE raw_lines AS SELECT * FROM read_parquet(?)", [str(data)])
        for filename in ("01_staging.sql", "02_dimensions.sql", "03_facts.sql"):
            connection.execute((args.upstream / "sql" / filename).read_text(encoding="utf-8"))
        for case in manifest["cases"]:
            for step_number, step in enumerate(case["steps"], 1):
                expected = step["expected"]
                if "reference" not in expected:
                    continue
                key = f"{case['id']}.{step_number}"
                if key in gold["results"]:
                    raise ValueError(f"Duplicate case step: {key}")
                gold["results"][key] = build_result(connection, expected)

    target = HERE / "gold.json"
    serialized = json.dumps(gold, ensure_ascii=False, indent=2) + "\n"
    if args.check:
        recorded = json.loads(target.read_text(encoding="utf-8"))
        if recorded != gold:
            changed = [key for key in sorted(recorded["results"].keys() | gold["results"].keys())
                       if recorded["results"].get(key) != gold["results"].get(key)]
            raise SystemExit(f"Gold results differ. Affected steps: {', '.join(changed)}")
    else:
        target.write_text(serialized, encoding="utf-8", newline="\n")
    print(f"{'Verified' if args.check else 'Built'} {len(gold['results'])} gold steps from {len(manifest['cases'])} cases.")


if __name__ == "__main__":
    main()
