"""Two-month net sales comparison over the Retail sales facts."""

from contextlib import closing
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import re

import duckdb

from .warehouse import DEFAULT_DATABASE


FIRST_COMPARISON = "2010-01"
LAST_COMPARISON = "2011-11"
MONTH_PATTERN = re.compile(r"\d{4}-\d{2}")
PENNY = Decimal("0.01")

SCOPED_FACTS = """
WITH settings AS (
    SELECT CAST(? AS DATE) AS previous_start,
           CAST(? AS DATE) AS current_start,
           CAST(? AS DATE) AS next_start,
           CAST(? AS VARCHAR) AS selected_country,
           CAST(? AS VARCHAR) AS selected_sku
),
scoped_facts AS (
    SELECT f.stock_code, f.line_type, CAST(f.amount AS DECIMAL(24, 6)) AS amount,
           f.invoice_date >= s.current_start AS is_current
    FROM fact_sales f
    CROSS JOIN settings s
    WHERE f.invoice_date >= s.previous_start AND f.invoice_date < s.next_start
      AND (s.selected_country IS NULL OR f.country = s.selected_country)
      AND (s.selected_sku IS NULL OR f.stock_code = s.selected_sku)
)
"""

MONTHLY_TOTALS = SCOPED_FACTS + """
, month_totals AS (
    SELECT is_current,
           COUNT(*) AS row_count,
           SUM(amount) FILTER (WHERE line_type = 'sale') AS gross,
           -SUM(amount) FILTER (WHERE line_type = 'return') AS deduction
    FROM scoped_facts
    GROUP BY is_current
)
SELECT period.is_current, COALESCE(t.row_count, 0),
       COALESCE(t.gross, 0), COALESCE(t.deduction, 0)
FROM (VALUES (FALSE), (TRUE)) AS period(is_current)
LEFT JOIN month_totals t USING (is_current)
ORDER BY period.is_current
"""

CHECK_SCOPE = """
SELECT
    CAST(? AS VARCHAR) IS NULL OR EXISTS (SELECT 1 FROM fact_sales WHERE country = ?),
    CAST(? AS VARCHAR) IS NULL OR EXISTS (SELECT 1 FROM dim_product WHERE stock_code = ?)
"""


def status_response(status, context, message, **details):
    return {"status": status, "context": context, "message": message, **details}


def month_start(month: str | None) -> date | None:
    if month is None or not MONTH_PATTERN.fullmatch(month):
        return None
    try:
        return date.fromisoformat(f"{month}-01")
    except ValueError:
        return None


def shift_month(first_day: date, offset: int) -> date:
    year, month_index = divmod(first_day.year * 12 + first_day.month - 1 + offset, 12)
    return date(year, month_index + 1, 1)


def money(amount: Decimal) -> str:
    rounded = amount.quantize(PENNY, rounding=ROUND_HALF_UP)
    return format(abs(rounded) if rounded.is_zero() else rounded, ".2f")


def period_summary(row):
    _, count, gross, deduction = row
    return {
        "gross_sales": money(gross),
        "return_deduction": money(deduction),
        "net_sales": money(gross - deduction),
        "has_records": count > 0,
    }


def headline(focus, amount, net_delta):
    labels = {
        "net_delta": "净销售额",
        "return_delta": "退货冲减额",
        "return_impact": "退货变化对净销售额的影响",
    }
    label = labels[focus]
    displayed_amount = f"£{abs(amount):,.2f}"
    if focus == "return_impact":
        if amount > 0 and net_delta < 0:
            return f"退货冲减额减少，对净销售额的影响为 +{displayed_amount}，抵消了部分下滑。"
        if amount > 0:
            return f"退货冲减额减少 {displayed_amount}，对净销售额的影响为 +{displayed_amount}。"
        if amount < 0:
            return f"退货冲减额增加 {displayed_amount}，对净销售额的影响为 −{displayed_amount}。"
        return "退货冲减额与上月持平，对净销售额的变动影响为 £0.00。"
    if amount == 0:
        return f"{label}与上月持平，差额为 £0.00。"
    direction = "增加" if amount > 0 else "减少"
    return f"{label}较上月{direction} {displayed_amount}。"


def validate_month(context):
    month = context["month"]
    if month_start(month) is None:
        return status_response("clarify", context, "请提供有效的年月，例如 2010-02。")
    if not FIRST_COMPARISON <= month <= LAST_COMPARISON:
        return status_response(
            "out_of_range", context, f"可比较的完整月份为 {FIRST_COMPARISON} 至 {LAST_COMPARISON}。"
        )
    return None


def query_two_months(sql, *, month, country, sku, database):
    """Validate a comparison scope and execute a parameterized two-month query."""
    context = {"month": month, "country": country, "sku": sku}
    issue = validate_month(context)
    if issue:
        return issue, []

    current_start = month_start(month)
    previous_start = shift_month(current_start, -1)
    next_start = shift_month(current_start, 1)
    period = {"previous_month": previous_start.isoformat()[:7], "currency": "GBP"}
    try:
        with closing(duckdb.connect(str(database), read_only=True)) as connection:
            country_known, sku_known = connection.execute(CHECK_SCOPE, [country, country, sku, sku]).fetchone()
            if not country_known or not sku_known:
                field = "国家" if not country_known else "SKU"
                return status_response("clarify", context, f"请确认有效的{field}筛选值。"), []
            rows = connection.execute(sql, [previous_start, current_start, next_start, country, sku]).fetchall()
    except duckdb.Error:
        return status_response(
            "query_error", context, "查询失败，请确认本地数据仓库可用后按原条件重试。", **period
        ), []
    return {"status": "answer", "context": context, **period}, rows


def query_monthly_sales(
    *,
    month: str | None,
    country: str | None = None,
    sku: str | None = None,
    focus: str = "net_delta",
    database: Path = DEFAULT_DATABASE,
) -> dict:
    """Query both periods once and present the requested comparison field."""
    context = {"month": month, "country": country, "sku": sku}
    if focus not in ("net_delta", "return_delta", "return_impact"):
        return status_response("unsupported", context, "当前支持净销售额差额、退货冲减额差额和退货对净额的影响。")

    scope, rows = query_two_months(MONTHLY_TOTALS, month=month, country=country, sku=sku, database=database)
    if scope["status"] != "answer":
        return scope

    before, after = rows
    if before[1] == 0 and after[1] == 0:
        return {**scope, "status": "no_data", "message": "当前条件下两个月均无记录。"}

    gross_delta = after[2] - before[2]
    return_delta = after[3] - before[3]
    return_impact = -return_delta
    net_delta = gross_delta + return_impact
    amounts = {"gross_delta": gross_delta, "return_delta": return_delta, "return_impact": return_impact, "net_delta": net_delta}
    comparison = focus == "return_delta"

    return {
        **scope,
        "kind": "comparison" if comparison else "breakdown",
        **({"metric": "return_deduction"} if comparison else {}),
        "previous": period_summary(before),
        "current": period_summary(after),
        **{field: money(amount) for field, amount in amounts.items()},
        "primary": {"field": focus, "amount": money(amounts[focus]), "summary": headline(focus, amounts[focus], net_delta)},
    }


def query_month_metric(*, month, country, sku, metric, database=DEFAULT_DATABASE):
    """Read only the selected period's value using the existing sales definitions."""
    scope, rows = query_two_months(MONTHLY_TOTALS, month=month, country=country, sku=sku, database=database)
    if scope["status"] != "answer":
        return scope
    context = scope["context"]
    current = period_summary(rows[1])
    if not current["has_records"]:
        return status_response("no_data", context, "当前筛选月份没有记录。", currency="GBP")
    return {
        "status": "answer",
        "context": context,
        "currency": "GBP",
        "kind": "metric",
        "metric": metric,
        "value": current[metric],
    }
