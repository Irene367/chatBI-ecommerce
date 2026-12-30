"""Align a supported task to the scope accepted by the fixed DuckDB queries."""

from pathlib import Path

from .business_dictionary import CURRENCY, DICTIONARY_VERSION, METRICS
from .monthly import month_start, query_month_metric, query_monthly_sales, shift_month, validate_month
from .ranking import query_product_ranking


TASKS = {
    "ranking": {"kind": "ranking", "by": "sku", "metric": "net_sales"},
    "net_delta": {"kind": "breakdown", "focus": "net_delta", "metric": "net_sales"},
    "return_impact": {"kind": "breakdown", "focus": "return_impact", "metric": "net_sales"},
    "return_delta": {"kind": "comparison", "focus": "return_delta", "metric": "return_deduction"},
    "net_sales": {"kind": "metric", "metric": "net_sales"},
    "gross_sales": {"kind": "metric", "metric": "gross_sales"},
    "return_deduction": {"kind": "metric", "metric": "return_deduction"},
}


def execute_task(task: str, context: dict, database: Path, *, retry_spec: dict | None = None) -> dict:
    issue = validate_month(context)
    if issue:
        return issue

    definition = TASKS[task]
    kind, metric = definition["kind"], definition["metric"]
    month = month_start(context["month"])
    spec = {
        "version": DICTIONARY_VERSION,
        "kind": kind,
        "metric": metric,
        "focus": definition.get("focus", "net_delta" if kind == "ranking" else metric),
        "context": {**context},
        "previous_month": None if kind == "metric" else shift_month(month, -1).isoformat()[:7],
        "by": definition.get("by"),
        "currency": CURRENCY,
    }
    if retry_spec is not None and (
        not isinstance(retry_spec, dict) or type(retry_spec.get("version")) is not int or retry_spec != spec
    ):
        raise ValueError("重试的查询规格与原任务或筛选不一致。")

    if spec["kind"] == "ranking":
        result = query_product_ranking(**spec["context"], database=database)
    elif spec["kind"] == "metric":
        result = query_month_metric(**spec["context"], metric=spec["metric"], database=database)
    else:
        result = query_monthly_sales(**spec["context"], focus=spec["focus"], database=database)

    # The fixed queries validate canonical country and SKU values before aggregating.
    if result["status"] in ("answer", "no_data", "query_error"):
        description = METRICS[spec["focus"]]["description"]
        if kind == "ranking":
            description += " 仅比较差额为负的商品，取差额从小到大的前 5 名，同额按 SKU 排序。"
        return {**result, "query_spec": spec, "metric_definition": description}
    return result
