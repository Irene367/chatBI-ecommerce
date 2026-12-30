"""Route supported Chinese monthly sales and product ranking questions."""

from pathlib import Path
import re

from .business_dictionary import mentions_metric
from .monthly import month_start, shift_month, status_response
from .queryspec import execute_task
from .warehouse import DEFAULT_DATABASE

MONTH_MENTION = re.compile(
    r"(?<!\d)(?:(\d{4})-([0-9]{2})(?![\d-])|(?:(\d{4})\s*年\s*)?([0-9]{1,2})\s*月)"
)
BASELINE_FIRST = re.compile(r"^\s*(?:相比|相较于?|比起|对比|从)[\s，,:：]*$")
COMPARISON_WORDS = re.compile(r"环比|相比|相较|上月|上个?月|比|多了|少了|增加|减少|下滑|下降|变化|差多少|差额")
INLINE_SCOPE = re.compile(
    r"只看|仅看|改看|全市场|全商品|按(?:地区|国家)|"
    r"英国|法国|荷兰|德国|美国|United Kingdom|France|Germany|Netherlands|\bSKU\s*[:：]?\s*(?=[a-z0-9]*\d)[a-z0-9]+\b",
    re.IGNORECASE,
)


def resolve_month(question: str, confirmed_month: str | None) -> tuple[str | None, str | None]:
    months = list(MONTH_MENTION.finditer(question))
    if not months:
        return confirmed_month, None
    if len(months) > 2:
        return None, "请明确一个查询月份和相邻的上月。"

    values = [(match[1] or match[3], int(match[2] or match[4])) for match in months]
    if any(not 1 <= number <= 12 for _, number in values):
        return None, "月份须在 1 至 12 之间。"

    if BASELINE_FIRST.fullmatch(question[:months[0].start()]):
        if len(values) == 2:
            values.reverse()
        else:
            anchor = month_start(confirmed_month)
            if anchor is None:
                return None, "请先明确要分析的月份，再确认比较期。"
            values.insert(0, (f"{anchor.year:04d}", anchor.month))
    year, number = values[0]
    if year is None:
        confirmed_start = month_start(confirmed_month)
        if confirmed_start:
            year = str(confirmed_start.year)
        elif len(values) == 2 and values[1][0] is not None:
            baseline_year, baseline_number = values[1]
            year = str(int(baseline_year) + int(number == 1 and baseline_number == 12)).zfill(4)
        else:
            return None, "请补充年份，例如 2010 年 2 月。"

    current_month = f"{year}-{number:02d}"
    current_start = month_start(current_month)
    if current_start is None:
        return None, "请提供一个有效的年月。"
    if len(values) == 2:
        if current_start.year == 1 and current_start.month == 1:
            return None, "请提供有效的查询月份及上月。"
        baseline = shift_month(current_start, -1)
        baseline_year, baseline_number = values[1]
        if baseline_number != baseline.month or (baseline_year and int(baseline_year) != baseline.year):
            return current_month, f"当前支持相邻月份环比。{current_month} 的比较期为 {baseline.isoformat()[:7]}，请确认。"
    return current_month, None


def detect_task(question: str) -> str | None:
    if (
        re.search(r"商品|产品|\bSKU\b", question, re.IGNORECASE)
        and re.search(r"拖累|降幅|下滑|下降|跌幅", question)
        and re.search(r"哪[些几个]|排行|排名|最多|最大|Top", question, re.IGNORECASE)
    ):
        return "ranking"
    if (
        (mentions_metric(question, "net_sales") and (
            mentions_metric(question, "gross_sales") or re.search(r"拆|下滑原因|下滑主要来自", question)
        ))
        or re.search(r"(?:这次|本月|当月)\s*(?:净销售额)?\s*下滑(?:主要来自|原因|怎么拆)", question)
    ):
        return "net_delta"
    if mentions_metric(question, "return_deduction"):
        if re.search(r"影响|拖累|抵消", question):
            return "return_impact"
        if COMPARISON_WORDS.search(question):
            return "return_delta"
        return "return_deduction"
    if mentions_metric(question, "gross_sales"):
        return "gross_sales"
    if mentions_metric(question, "net_sales"):
        return "net_delta" if COMPARISON_WORDS.search(question) else "net_sales"
    return None


def unsupported_question(question: str) -> str | None:
    if re.search(r"到账|退款流水|原订单|原单号|原单", question):
        return "当前可比较相邻月份的销售和退货发票金额。退款到账及退货原单关联缺少数据。"
    if re.search(r"同比|去年同月", question):
        return "当前支持所选月份与上一个自然月的环比。"
    if re.search(r"品类|销售渠道|按渠道|各渠道", question):
        return "数据中有商品 SKU 和国家，可以按这两个维度查询。"
    if mentions_metric(question, "sales_order_count"):
        return "销售订单数按销售发票去重，本版问数支持毛销售额、净销售额和退货冲减额。"
    return None


def metric_clarification(question: str) -> str | None:
    if re.search(r"(?<![A-Za-z])GMV(?![A-Za-z])", question, re.IGNORECASE):
        return "你想查毛销售额，还是扣除退货后的净销售额？"
    return None


def ask_monthly_sales(
    question: str,
    *,
    confirmed_month: str | None,
    country: str | None = None,
    sku: str | None = None,
    database: Path = DEFAULT_DATABASE,
) -> dict:
    """Accept a question and a confirmed dashboard or conversation scope."""
    context = {"month": confirmed_month, "country": country, "sku": sku}
    unsupported = unsupported_question(question)
    if unsupported:
        return status_response("unsupported", context, unsupported)
    if INLINE_SCOPE.search(question):
        return status_response("clarify", context, "请先通过国家或 SKU 参数确认筛选，再提交月度问数。")

    month, clarification = resolve_month(question, confirmed_month)
    if clarification:
        return status_response("clarify", context, clarification)

    task = detect_task(question)
    if not task:
        clarification = metric_clarification(question)
        if clarification:
            return status_response("clarify", context, clarification)
        return status_response("unsupported", context, "当前支持月度净销售额拆解、退货环比及影响，以及商品拖累排行。")
    return execute_task(task, {**context, "month": month}, database)
