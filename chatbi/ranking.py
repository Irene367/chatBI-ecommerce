"""Rank products by their negative contribution to monthly net sales."""

from pathlib import Path

from .monthly import SCOPED_FACTS, money, query_two_months
from .warehouse import DEFAULT_DATABASE


PRODUCT_RANKING = SCOPED_FACTS + """
, product_totals AS (
    SELECT stock_code AS sku,
           COALESCE(SUM(amount) FILTER (WHERE NOT is_current), 0) AS previous,
           COALESCE(SUM(amount) FILTER (WHERE is_current), 0) AS current,
           COUNT(*) FILTER (WHERE NOT is_current) > 0 AS previous_has_records,
           COUNT(*) FILTER (WHERE is_current) > 0 AS current_has_records
    FROM scoped_facts
    GROUP BY stock_code
),
top_drags AS (
    SELECT *, current - previous AS delta
    FROM product_totals
    WHERE current < previous
    ORDER BY delta, sku
    LIMIT 5
)
SELECT activity.has_records, r.sku, p.description, r.previous, r.current, r.delta,
       r.previous_has_records, r.current_has_records
FROM (SELECT EXISTS (SELECT 1 FROM product_totals) AS has_records) AS activity
LEFT JOIN top_drags r ON TRUE
LEFT JOIN dim_product p ON p.stock_code = r.sku
ORDER BY r.delta, r.sku
"""


def query_product_ranking(
    *, month: str | None, country: str | None = None, sku: str | None = None,
    database: Path = DEFAULT_DATABASE,
) -> dict:
    """Return up to five negative SKU deltas, based on both months' records."""
    scope, rows = query_two_months(PRODUCT_RANKING, month=month, country=country, sku=sku, database=database)
    result = {**scope, "kind": "ranking", "by": "sku", "rows": []}
    if scope["status"] != "answer":
        return result

    if not rows[0][0]:
        return {**result, "status": "no_data", "message": "当前条件下两个月均无记录。"}
    if rows[0][1] is None:
        return {**result, "message": "当前筛选下没有净销售额下降的商品。"}

    for rank, (_, key, name, previous, current, delta, previous_exists, current_exists) in enumerate(rows, 1):
        result["rows"].append({
            "rank": rank,
            "key": key,
            "name": name or key,
            "previous": money(previous),
            "current": money(current),
            "delta": money(delta),
            "previous_has_records": previous_exists,
            "current_has_records": current_exists,
        })
    return result
