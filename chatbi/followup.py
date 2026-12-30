"""Business evidence for comparing and inheriting already supported query tasks."""

from dataclasses import dataclass
import re

from .business_dictionary import COUNTRY_ALIASES, mentions_metric
from .intents import COMPARISON_WORDS, MONTH_MENTION, resolve_month
from .monthly import month_start, shift_month
from .queryspec import TASKS


PRODUCTS = re.compile(r"商品|产品|\bSKU\b", re.IGNORECASE)
ORDERING = re.compile(r"排行|排名|排序|前\s*[五几\d]+|top|哪[些几个项]|最大|最多|最差|谁", re.IGNORECASE)
DRAG = re.compile(r"拖累|降幅|下滑|下跌|下降|跌幅|拉低|回落|跌得")
NET = re.compile(r"净销售额|销售净额|净额")
DECOMPOSE = re.compile(r"拆解|拆开|拆一下|分别|各占|各贡献|归因|各影响")
NET_CHANGE = re.compile(r"(?:净销售额|销售净额|净额)(?:的)?(?:差额?|落差|变化)")
TASK_REFERENCE = re.compile(
    r"(?:还是|沿用|按照?|照)(?:刚才|上一轮|上轮|原先|之前|原(?:来的)?)(?:的)?"
    r"(?:(?:拆(?:解)?净额|净额拆解)(?:的)?)?(?:口径|指标|任务)"
    r"|(?:重算|重查|再(?:算|查))(?:一下)?(?:刚才(?:的)?|这个|那个)(?:净额差|金额|指标|数值|数字|值)"
)
CAUSE = re.compile(r"来自哪|差在|原因|因为什么|怎么拆|哪里造成|主要花在|谁造成|什么造成")
CASH_GROSS = re.compile(r"退货前.{0,12}(?:销售额|销售金额)")
RETURN_CHANGE = re.compile(r"增长|上升|降了|涨了|差了|多出|少了多少|增减|变动")
SCOPE_PREFIX = r"(?:(?:那|然后|接着|再)\s*)?"
SCOPE_SUFFIX = r"(?:\s*[，,]?\s*(?:其他(?:条件|项)?(?:不变|不动|保持(?:不变)?|照旧)|其余(?:条件|项)?(?:不变|不动|保持|照旧)))?\s*[呢吧呀]?"
COUNTRY_VALUES = "|".join(re.escape(word) for word in (*COUNTRY_ALIASES, *COUNTRY_ALIASES.values()))
COUNTRY_ONLY = re.compile(
    SCOPE_PREFIX + r"(?:(?:只看|仅看|仅限|只限|改看|切到|换到|换成|(?:国家|市场)(?:改成|改为|切到|换到|换成|选))\s*(?P<set>" +
    COUNTRY_VALUES + r")|(?P<clear>不限国家|全市场|所有国家|取消国家筛选|清除国家筛选|移除国家筛选))" + SCOPE_SUFFIX,
    re.IGNORECASE,
)
MONTH_ONLY = re.compile(
    SCOPE_PREFIX + r"(?:把)?(?:月份\s*)?(?:拨到|改看|改成|换到|换成|切到|只看)\s*(?P<month>(?:(?:\d{4}\s*年\s*)?\d{1,2}\s*月|\d{4}-\d{2}|上个?月|本月))" +
    SCOPE_SUFFIX
)
SKU_ONLY = re.compile(
    SCOPE_PREFIX + r"(?:(?:只看|改看|仅看|切到|换成)\s*(?:SKU\s*[:：]?\s*)?(?P<set>[0-9]{4,}[A-Z0-9]*)|(?P<clear>不限商品|全部商品|所有商品|全商品))" +
    SCOPE_SUFFIX,
    re.IGNORECASE,
)
PREVIOUS = re.compile(r"(?:上个?月|前一个(?:自然)?月|前一月|前月|上一个自然月|上期)")
PREVIOUS_EDIT = re.compile(r"(?:往|向)前(?:[挪移](?:一|1)格|(?:一|1)个自然月)")
CURRENT = re.compile(r"本月|当月|这个月|所选月|本期")
CHINESE_MONTHS = dict(zip("一 二 三 四 五 六 七 八 九 十 十一 十二".split(), range(1, 13)))
CHINESE_MONTH = re.compile(r"(?<![一二三四五六七八九十])([一二三四五六七八九十]{1,2})\s*月份?")
CALENDAR_DATE = re.compile(MONTH_MENTION.pattern + "|" + CHINESE_MONTH.pattern + "|" + PREVIOUS_EDIT.pattern)
BASELINE_CUE = re.compile(r"(?:相比|相较于?|比起|较|比|对比)\s*$")
COMPARISON_LINK = re.compile(r"(?:与|跟|和|拿|用)\s*$")
BASELINE_PREFIX = re.compile(r"(?:比较月|比较期|对比月|对比期|参照月|参照期|基期)\s*(?:是|为|选|用|[:：])?\s*$")
COMPARISON_END = re.compile(r"^\s*(?:相比|相较|比|作对比)")
BASELINE_LABEL = re.compile(r"^\s*(?:为|作(?:为)?)\s*(?:参照|基准|基期|比较期|对比期)")
QUERY_LABEL = re.compile(r"(?:查询月|分析月|当前月)\s*(?:仍是|仍为|改为|设为|是|为|用|[:：])?\s*$")
LEADING_BASELINE = re.compile(r"(?:相比|相较于?|比起|对比|与|跟|和|较|比)\s*")
ROLE_ISSUE = "请分别确认要查的月份和要对比的月份。"


def task_evidence(question, dashboard_topic, periods=None):
    """Return an unambiguous task or the China-language prompt for a choice."""
    ranking = bool(PRODUCTS.search(question) and ORDERING.search(question) and DRAG.search(question))
    components = (mentions_metric(question, "gross_sales") or "毛销" in question) and "退货" in question
    split = bool(components and DECOMPOSE.search(question))
    net_topic = NET.search(question) or (
        dashboard_topic == "net_sales_change" and not mentions_metric(question, "gross_sales") and "退货" not in question
    )
    cause = bool(net_topic and DRAG.search(question) and CAUSE.search(question))
    # A cause request and an explicit product breakdown can be two distinct tasks.
    if ranking and (split or (cause and re.search(r"先|再|另外|然后|以及|同时", question))):
        return None, "你想先拆解净销售额，还是先看商品拖累排行？"
    if ranking:
        return "ranking", None
    if split or cause or (NET.search(question) and DECOMPOSE.search(question)):
        return "net_delta", None
    if CASH_GROSS.search(question):
        return "gross_sales", None
    if mentions_metric(question, "return_deduction"):
        if re.search(r"影响|拖累|抵消|贡献", question):
            return "return_impact", None
        if COMPARISON_WORDS.search(question) or RETURN_CHANGE.search(question):
            return "return_delta", None
        return "return_deduction", None
    if mentions_metric(question, "gross_sales"):
        return "gross_sales", None
    if NET.search(question):
        if NET_CHANGE.search(question) or periods and periods.baseline or COMPARISON_WORDS.search(question):
            return "net_delta", None
        if re.search(r"多少|多大|几[元镑]|查看|看看|查一下|给出|计算|告诉我|(?:先|只|再)看", question):
            return "net_sales", None
    if re.fullmatch(r"\s*(?:我想|帮我|请)?(?:看一下|看看|看)?(?:主要)?(?:看下)?(?:拖累|拖累因素)[。？！?!\s]*", question):
        return None, "你想拆解净销售额变化，还是查看商品拖累排行？"
    return None, None


def scope_only(question):
    """A whole-turn scope edit has no new metric, ordering, or comparison request."""
    text = question.strip(" 。？！?!")
    for name, pattern in (("country", COUNTRY_ONLY), ("month", MONTH_ONLY), ("sku", SKU_ONLY)):
        match = pattern.fullmatch(text)
        if not match:
            continue
        if name == "month":
            return name, {"op": "set", "mention": match["month"]}
        if match["clear"]:
            return name, {"op": "clear", "mention": match["clear"]}
        return name, {"op": "set", "mention": match["set"]}
    return None


@dataclass(frozen=True)
class PeriodEvidence:
    current: str | None = None
    baseline: str | None = None
    issue: str | None = None


def marks_baseline(question, match):
    before, after = question[:match.start()], question[match.end():]
    return bool(BASELINE_CUE.search(before) or BASELINE_PREFIX.search(before) or BASELINE_LABEL.match(after)
                or (COMPARISON_LINK.search(before) and COMPARISON_END.match(after)))


def period_evidence(question):
    """Assign month roles from phrasing before imposing the adjacent-month constraint."""
    dates = list(CALENDAR_DATE.finditer(question))
    baselines = [match for match in dates if marks_baseline(question, match)]
    relative = [match for match in PREVIOUS.finditer(question) if marks_baseline(question, match)]
    baselines.extend(relative)
    explicit_current = [match for match in dates if QUERY_LABEL.search(question[:match.start()])]
    if len(baselines) > 1 or any(match in baselines for match in explicit_current):
        return PeriodEvidence(issue=ROLE_ISSUE)
    current = [match for match in dates if match not in baselines]
    if len(current) > 1:
        return PeriodEvidence(issue=ROLE_ISSUE)
    return PeriodEvidence(
        current[0].group() if current else None,
        baselines[0].group() if baselines else None,
    )


def resolve_query_month(mention, anchor):
    if MONTH_MENTION.search(mention):
        return resolve_month(mention, anchor)
    start = month_start(anchor)
    if start:
        chinese = CHINESE_MONTH.search(mention)
        if chinese and chinese[1] in CHINESE_MONTHS:
            return f"{start.year:04d}-{CHINESE_MONTHS[chinese[1]]:02d}", None
        if anchor != "0001-01" and (PREVIOUS.search(mention) or PREVIOUS_EDIT.search(mention)):
            return shift_month(start, -1).isoformat()[:7], None
        if CURRENT.search(mention):
            return anchor, None
    return None, "请确认查询月份，例如 2010 年 2 月。"


def matches_previous(mention, current):
    start = month_start(current)
    if not isinstance(mention, str) or not start or current == "0001-01":
        return False
    previous = shift_month(start, -1).isoformat()[:7]
    fragment = LEADING_BASELINE.sub("", mention.strip(), count=1)
    if PREVIOUS.fullmatch(fragment):
        return True
    month, issue = resolve_query_month(fragment, previous)
    return issue is None and month == previous


def is_comparison(task):
    return task in TASKS and TASKS[task]["kind"] != "metric"
