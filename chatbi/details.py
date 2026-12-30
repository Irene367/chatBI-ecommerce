"""Read and reconcile return-invoice lines for one answer snapshot."""

from contextlib import closing
from pathlib import Path
import re

import duckdb

from .monthly import FIRST_COMPARISON, LAST_COMPARISON, money, month_start, shift_month
from .warehouse import DEFAULT_DATABASE


PAGE_SIZE = 20
DISPLAY_AMOUNT = re.compile(r"[0-9]+\.[0-9]{2}")

RETURNS_DETAIL = """
WITH filters AS (
    SELECT CAST(? AS DATE) AS start_date, CAST(? AS DATE) AS end_date,
           CAST(? AS VARCHAR) AS selected_country, CAST(? AS VARCHAR) AS selected_sku
),
matched AS (
    SELECT f.line_id, f.invoice, f.invoice_date, f.stock_code AS sku, f.country,
           f.quantity, f.unit_price, CAST(f.amount AS DECIMAL(24, 6)) AS amount
    FROM fact_sales f
    CROSS JOIN filters s
    WHERE f.invoice_date >= s.start_date AND f.invoice_date < s.end_date
      AND f.line_type = 'return'
      AND (s.selected_country IS NULL OR f.country = s.selected_country)
      AND (s.selected_sku IS NULL OR f.stock_code = s.selected_sku)
),
totals AS (
    SELECT COUNT(*) AS row_count, COALESCE(SUM(amount), 0) AS signed_total FROM matched
),
page_items AS (
    SELECT * FROM matched
    ORDER BY invoice_date DESC, invoice, sku, line_id
    LIMIT ? OFFSET ?
)
SELECT t.row_count, t.signed_total, r.line_id, r.invoice, r.invoice_date, r.sku,
       p.description, r.country, r.quantity, r.unit_price, r.amount
FROM totals t
LEFT JOIN page_items r ON TRUE
LEFT JOIN dim_product p ON p.stock_code = r.sku
ORDER BY r.invoice_date DESC, r.invoice, r.sku, r.line_id
"""


def read_snapshot(source, period):
    if not isinstance(source, dict) or source.get("currency") != "GBP":
        raise ValueError("该回答缺少可核对的英镑金额。")
    answer_id = source.get("answer_id")
    context = source.get("context")
    totals = source.get("totals")
    if not isinstance(answer_id, str) or not answer_id or not isinstance(context, dict) or not isinstance(totals, dict):
        raise ValueError("该回答缺少下钻所需的查询快照。")
    month = context.get("month")
    country = context.get("country")
    sku = context.get("sku")
    if not isinstance(month, str) or not month_start(month) or not FIRST_COMPARISON <= month <= LAST_COMPARISON:
        raise ValueError("原回答的月份不在可查询范围内。")
    if any(value is not None and (not isinstance(value, str) or not value.strip()) for value in (country, sku)):
        raise ValueError("原回答的国家或 SKU 筛选无效。")
    previous = source.get("previous_month")
    if previous is not None and previous != shift_month(month_start(month), -1).isoformat()[:7]:
        raise ValueError("原回答的基期无效。")
    if period not in ("current", "previous") or (period == "previous" and previous is None):
        raise ValueError("原回答没有所选期间。")

    expected = totals.get(period)
    if not isinstance(expected, str) or not DISPLAY_AMOUNT.fullmatch(expected):
        raise ValueError("原回答没有所选期间可核对的退货冲减额。")
    return {
        "source_id": answer_id, "context": {"month": month, "country": country, "sku": sku},
        "period": period, "month": month if period == "current" else previous,
        "line_type": "return", "currency": "GBP", "expected_total": expected,
    }


def query_invoice_details(payload, database: Path = DEFAULT_DATABASE) -> dict:
    """Use one filtered DuckDB result for the full totals and ordered page."""
    if not isinstance(payload, dict):
        raise ValueError("明细请求格式无效。")
    scope = read_snapshot(payload.get("source"), payload.get("period"))
    page = payload.get("page", 1)
    if type(page) is not int or page < 1:
        raise ValueError("页码须为正整数。")
    start = month_start(scope["month"])
    offset = (page - 1) * PAGE_SIZE
    parameters = [start, shift_month(start, 1), scope["context"]["country"], scope["context"]["sku"], PAGE_SIZE, offset]

    try:
        with closing(duckdb.connect(str(database), read_only=True)) as connection:
            rows = connection.execute(RETURNS_DETAIL, parameters).fetchall()
    except duckdb.Error:
        return {**scope, "status": "query_error", "message": "明细查询失败，请按原回答条件重试。"}

    row_count, signed_total = rows[0][:2]
    page_count = max(1, (row_count + PAGE_SIZE - 1) // PAGE_SIZE)
    if page > page_count:
        raise ValueError("当前页码超出明细范围。")
    display_total = money(-signed_total)
    items = []
    for _, _, line_id, invoice, invoice_date, sku, name, country, quantity, unit_price, amount in rows:
        if line_id is None:
            continue
        items.append({
            "invoice": invoice, "invoice_date": invoice_date.isoformat(), "sku": sku, "name": name or sku,
            "country": country, "quantity": quantity, "unit_price": str(unit_price),
            "amount": money(amount), "line_type": "return",
        })
    return {
        **scope, "status": "detail_open", "row_count": row_count,
        "signed_total": money(signed_total), "display_total": display_total,
        "reconciled": display_total == scope["expected_total"],
        "page": page, "page_size": PAGE_SIZE, "page_count": page_count, "rows": items,
    }
