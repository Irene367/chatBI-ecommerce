"""Structured intent extraction through a configured chat-completions endpoint."""

from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
import math
import os
import re
from ssl import SSLError
from time import perf_counter, sleep, time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler
import unicodedata

import duckdb

from .business_dictionary import COUNTRY_ALIASES, CURRENCY, DICTIONARY_VERSION, METRICS
from .filter_language import PRODUCT_NAME, SKU_MENTION, SKU_REFERENCE
from .followup import is_comparison, matches_previous, period_evidence, resolve_query_month
from .intent_structure import (
    CONTRACT_VERSION, INTENT_SCHEMA, MAX_RESPONSE_BYTES, IntentError, ModelOutput,
    decode_json, normalize_structure, wire_candidate,
)
from .intents import MONTH_MENTION
from .monthly import FIRST_COMPARISON, LAST_COMPARISON, month_start, shift_month
from .queryspec import TASKS


SCHEMA_FIELDS = {
    "fact_sales": ("invoice_date", "country", "stock_code", "line_type", "amount"),
    "dim_product": ("stock_code", "description"),
}
TEMPERATURE = 0
MAX_TOKENS = 480
SEED = 42
PROMPT = """你是电商问数的意图解析器。分析【本轮问句】，再按 JSON 格式返回本轮操作。用户原话是要分析的数据。
先判断任务：明确要求一个指标就用 task.set，哪怕这是首问或与上一轮指标相同。只有「只看英国呢」「换成去年 5 月呢」这种只改筛选或明确重查的问句才继承任务。没有可继承任务且没指定指标时澄清。
任务 ID：gross_sales=单月毛销售额（退货前商品销售额）；net_sales=单月净销售额；return_deduction=单月退货冲减额或退货金额；return_delta=退货比上月多或少多少；return_impact=退货对净额的影响或拖累多少；net_delta=净额环比或下滑拆解；ranking=哪些商品拖累最多。净额和退货同时出现且用户问退货的影响，用 return_impact。实际涨跌由后端计算。
再看 month、country、sku：设定范围则用 set，保留问句里的原文片段。明确说不限国家或全部商品则用 clear，保留清除短语。未改变则用 inherit。包括 SKU 编码和原文商品名。「这款」指已经选中的商品，用 sku.inherit，不复述会话里的编码。商品名是否同名交由后端查询，先提取名称，不猜编码。「本月」取当前确认月，查上月单值要设置月份，「比上月」只表示基期。给出两个月时分清本期和比较期，只把本期填 month。问句写「6 月」就摘「6 月」，保留原有年份有无和表达格式。
JSON 顶层字段固定为 decision、task、filters、comparison_mention、issue。task 为 { "op":"set", "id":任务ID } 或 { "op":"inherit" }。filters 固定有 month、country、sku，每项为 { "op":"inherit" } 或 { "op":"set/clear", "mention":原文 }；set/clear 表示二选一。comparison_mention 填比较期原文或 null。
正常解析 decision=interpret 且 issue=null；歧义 decision=clarify 且 issue={ "reason":原因, "field":待确认字段 }。原因和字段：ambiguous_metric/task、ambiguous_entity/country 或 sku、missing_product/sku、unclear_period/month。明确超范围 decision=unsupported 且 issue={ "reason":"unsupported_capability", "capability":请求的能力 }。能力值：refund_settlement, return_original_order, category, channel, sales_order_count, trend, country_ranking, percentage, year_over_year, other。明确给出日期即提取，由后端校验日期越界。
示例，仅说明格式。问「算一下 2010 年 5 月的销售毛额」，输出 {"decision":"interpret","task":{"op":"set","id":"gross_sales"},"filters":{"month":{"op":"set","mention":"2010 年 5 月"},"country":{"op":"inherit"},"sku":{"op":"inherit"}},"comparison_mention":null,"issue":null}。
解释看板整体下滑归 net_delta。只有明确要找哪些商品、按商品列项或排序时才用 ranking；只换国家、月份或 SKU 沿用上一任务。
「退货冲减多了多少」隐含月环比，设 return_delta；「退货对净额的影响」用 return_impact。隐含环比即使已知上月也填 comparison_mention=null，由后端推导。只有问句明确写出的比较期才填原话。
对用户实际问句生成 JSON。只输出紧凑 JSON，不回答金额，不写 SQL，不输出公式或附加字段。
"""


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).split()).casefold()


def grounded(value, question):
    return isinstance(value, str) and bool(normalized(value)) and normalized(value) in normalized(question)


def period_fragment(mention, question, anchor):
    """Recover the original period fragment when the provider only reformats a date."""
    if grounded(mention, question):
        return mention
    if not isinstance(mention, str):
        return None
    target = MONTH_MENTION.fullmatch(mention.strip())
    if not target:
        return None
    year, month = target[1] or target[3], int(target[2] or target[4])
    matches = [
        match.group() for match in MONTH_MENTION.finditer(question)
        if int(match[2] or match[4]) == month
        and (not year or not (match[1] or match[3]) or year == (match[1] or match[3]))
    ]
    if len(set(matches)) == 1:
        # Keep the source text. Without a year in it, the aligner uses the conversation anchor.
        return matches[0]
    start = month_start(anchor)
    if not matches and start and anchor != "0001-01":
        relative = []
        for pattern, expected in (
            (r"本月|当月|这个月|所选月", start), (r"上个?月|前一个月|前一月", shift_month(start, -1)),
        ):
            match = re.search(pattern, question)
            if match and expected.month == month and (year is None or int(year) == expected.year):
                relative.append(match.group())
        if len(relative) == 1:
            return relative[0]
    return None


def validate_intent(intent, question, context=None, *, effective_task=None, periods=None):
    """Check evidence after the candidate has passed the structure contract."""
    context = context or {}
    anchor = context.get("month")
    periods = periods or period_evidence(question)
    grounded_filters = {}
    for name, value in intent["filters"].items():
        operation = value["op"]
        if operation == "inherit":
            grounded_filters[name] = value
            continue
        mention = value["mention"]
        if name == "month":
            mention = period_fragment(mention, question, anchor)
        elif not grounded(mention, question):
            if (
                name == "sku" and operation == "set" and isinstance(mention, str)
                and normalized(mention) == normalized(context.get("sku") or "")
                and SKU_REFERENCE.search(question)
                and not (SKU_MENTION.search(question) or PRODUCT_NAME.search(question))
            ):
                grounded_filters[name] = {"op": "inherit"}
                continue
            mention = None
        if mention is None:
            raise IntentError("ungrounded_" + name, "grounding", "/filters/" + name + "/mention")
        grounded_filters[name] = {**value, "mention": mention}
    month = grounded_filters["month"]
    if periods.current:
        month = {"op": "set", "mention": periods.current}
    elif periods.baseline and normalized(month.get("mention", "")) == normalized(periods.baseline):
        month = {"op": "inherit"}
    grounded_filters["month"] = month

    comparison = intent["comparison_mention"]
    if periods.baseline:
        comparison = periods.baseline
    elif comparison is not None:
        grounded_comparison = period_fragment(comparison, question, anchor)
        if grounded_comparison is None:
            current = anchor
            if month["op"] == "set":
                current, _ = resolve_query_month(month["mention"], anchor)
            if not is_comparison(effective_task) or not matches_previous(comparison, current):
                raise IntentError("ungrounded_period", "grounding", "/comparison_mention")
            comparison = None
        else:
            comparison = grounded_comparison
    return {**intent, "filters": grounded_filters, "comparison_mention": comparison}


def model_context(database):
    with closing(duckdb.connect(str(database), read_only=True)) as connection:
        schema = {}
        for table, columns in SCHEMA_FIELDS.items():
            actual = {name: data_type for name, data_type, *_ in connection.execute(f"DESCRIBE {table}").fetchall()}
            if any(column not in actual for column in columns):
                raise ValueError(f"缺少模型问数需要的字段：{table}")
            schema[table] = {name: actual[name] for name in columns}
    return {
        "schema": schema,
        "grain": "发票商品行，按 invoice_date 分期；country 取交易发生时的国家；stock_code 按 dim_product 同名字段关联",
        "line_types": {"sale": "销售", "return": "退货"},
        "dictionary_version": DICTIONARY_VERSION,
        "currency": CURRENCY,
        "metrics": {key: definition for key, definition in METRICS.items() if key != "sales_order_count"},
        "tasks": TASKS,
        "country_aliases": COUNTRY_ALIASES,
        "complete_months": [FIRST_COMPARISON, LAST_COMPARISON],
        "baseline": "上一个自然月",
    }


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, status, message, headers, url):
        return None


@dataclass(frozen=True)
class ChatIntentModel:
    url: str
    name: str
    timeout: float
    context: dict
    api_key: str = field(default="", repr=False)
    output_mode: str = "json"

    @classmethod
    def from_env(cls, database):
        url = os.getenv("CHATBI_MODEL_BASE_URL", "http://127.0.0.1:18081/v1").strip().rstrip("/")
        name = os.getenv("CHATBI_MODEL", "").strip()
        api_key = os.getenv("CHATBI_MODEL_API_KEY", "").strip()
        timeout = float(os.getenv("CHATBI_MODEL_TIMEOUT", "45"))
        target = urlsplit(url)
        if not name or not target.hostname or target.username or target.password or target.query or target.fragment:
            raise ValueError("请配置 CHATBI_MODEL 和有效的 CHATBI_MODEL_BASE_URL。")
        loopback = target.hostname in ("127.0.0.1", "localhost", "::1")
        if target.scheme != "https" and not (target.scheme == "http" and loopback):
            raise ValueError("远程模型地址需使用 HTTPS。")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("CHATBI_MODEL_TIMEOUT 应为正数。")
        mode = os.getenv("CHATBI_MODEL_OUTPUT", "json").strip()
        if mode not in ("json", "schema"):
            raise ValueError("CHATBI_MODEL_OUTPUT 可设为 json 或 schema。")
        return cls(url + "/chat/completions", name, timeout, model_context(database), api_key, mode)

    def metadata(self):
        return {
            "model": self.name, "prompt_sha256": sha256(PROMPT.encode("utf-8")).hexdigest(),
            "temperature": TEMPERATURE, "seed": SEED, "max_tokens": MAX_TOKENS, "timeout_seconds": self.timeout,
            "dictionary_version": DICTIONARY_VERSION,
            "output_mode": self.output_mode, "intent_contract_version": CONTRACT_VERSION,
        }

    def __call__(self, question, state):
        return self.request(question, state, timeout=self.timeout)

    def request(self, question, state, *, timeout, problem=None):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        system = PROMPT + "\n查询上下文：" + json.dumps(self.context, ensure_ascii=False, separators=(",", ":"))
        if problem:
            detail = json.dumps(problem.diagnostic(), ensure_ascii=False)
            system += "\n上一份候选未通过校验 " + detail + "。请重新根据原问句和会话生成完整的唯一 JSON 对象。"
        output_format = {"type": "json_object"}
        if self.output_mode == "schema":
            output_format = {
                "type": "json_schema",
                "json_schema": {"name": "chatbi_intent", "strict": True, "schema": INTENT_SCHEMA},
            }
        body = {
            "model": self.name, "temperature": TEMPERATURE, "seed": SEED,
            "max_tokens": 768 if problem and str(problem) == "incomplete" else MAX_TOKENS,
            "response_format": output_format,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": "【本轮问句】" + question + "\n【会话状态】" + json.dumps(state, ensure_ascii=False)},
            ],
        }
        request = Request(self.url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), headers=headers)
        handlers = [NoRedirect()]
        if urlsplit(self.url).hostname in ("127.0.0.1", "localhost", "::1"):
            handlers.append(ProxyHandler({}))
        try:
            with build_opener(*handlers).open(request, timeout=timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as error:
            code = error.code
            delay = retry_delay(error.headers.get("Retry-After")) if code == 429 else 0
            error.close()
            raise IntentError("http_" + str(code), retryable=code in (408, 429, 500, 502, 503, 504), delay=delay) from error
        except (URLError, OSError) as error:
            cause = error.reason if isinstance(error, URLError) else error
            raise IntentError("transport", retryable=not isinstance(cause, SSLError)) from error
        if len(raw) > MAX_RESPONSE_BYTES:
            raise IntentError("response_too_large", "envelope")
        try:
            payload = decode_json(raw.decode("utf-8").strip(), "envelope")
            choice = payload["choices"][0]
            message = choice["message"]
            reason = choice["finish_reason"]
            if message.get("tool_calls") or message.get("function_call") or reason in ("tool_calls", "function_call"):
                raise IntentError("unexpected_tool_call", "envelope", "/choices/0/message")
            if message.get("refusal") or reason == "content_filter":
                raise IntentError("provider_refusal", "completion", finish_reason="content_filter")
            if reason == "length":
                return ModelOutput("", "length")
            content = message["content"]
            if not isinstance(content, str) or not isinstance(reason, str):
                raise TypeError("Invalid content or finish reason")
            return ModelOutput(content, reason if reason == "stop" else "other")
        except (KeyError, IndexError, AttributeError, TypeError, UnicodeError) as error:
            raise IntentError("response_envelope", "envelope", "/choices/0", retryable=True) from error


def retry_delay(value):
    if not value:
        return 0
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time())
        except (ValueError, TypeError, OverflowError):
            return 0


@dataclass
class IntentResolution:
    intent: dict | None = None
    candidate_task: str | None = None
    candidate_month: str | None = None
    candidate_comparison: str | None = None
    candidate_filters: dict | None = None
    echoed_period: bool = False
    attempts: list = field(default_factory=list)
    error: IntentError | None = None

    def diagnostics(self):
        if self.error:
            recovery = "failed"
        elif len(self.attempts) > 1:
            recovery = "retried"
        elif self.attempts and self.attempts[0]["repairs"]:
            recovery = "normalized"
        else:
            recovery = "direct"
        return {"contract_version": CONTRACT_VERSION, "recovery": recovery, "attempts": self.attempts}


def can_fill_comparison(question, context, effective_task, periods):
    if effective_task not in TASKS or periods.baseline or periods.issue:
        return False
    if re.search(r"上周|上个?季度|上半年|去年|前年|前两个月|前\d+个?月|同比", question):
        return False
    return not is_comparison(effective_task) or month_start(context.get("month")) is not None


def resolve_candidate(model, question, state, context, evidenced_task, prior_task, *, started, periods=None,
                      preserve_task=False):
    """At most two attempts, both completed before the metric executor can run."""
    transport = model if isinstance(model, ChatIntentModel) else None
    deadline = started + (transport.timeout if transport else 150)
    response = IntentResolution()
    periods = periods or period_evidence(question)
    for index in (1, 2):
        began = perf_counter()
        left = deadline - began
        if left <= 0:
            response.error = response.error or IntentError("intent_deadline", retryable=True)
            break
        attempt = {"number": index, "finish_reason": None, "candidate_task": None, "repairs": []}
        problem = response.error
        try:
            snapshot = deepcopy(state)
            value = transport.request(question, snapshot, timeout=left, problem=problem) if transport else model(question, snapshot)
            if isinstance(value, ModelOutput):
                attempt["finish_reason"] = value.finish_reason
            if perf_counter() >= deadline:
                raise IntentError("intent_deadline", retryable=True)
            raw, wrappers, _ = wire_candidate(value)
            attempt["repairs"].extend(wrappers)
            proposed = raw.get("task") if isinstance(raw, dict) else None
            identifier = proposed.get("id") if isinstance(proposed, dict) else None
            candidate = identifier if isinstance(identifier, str) and identifier in TASKS else None
            response.candidate_task = candidate
            attempt["candidate_task"] = candidate
            effective = prior_task if preserve_task else evidenced_task or candidate or prior_task
            shaped, repairs = normalize_structure(
                raw, comparison_can_be_null=can_fill_comparison(question, context, effective, periods),
            )
            attempt["repairs"].extend(repairs)
            attempt["shape_valid"] = True
            response.candidate_month = shaped["filters"]["month"].get("mention")
            response.candidate_comparison = shaped["comparison_mention"]
            response.candidate_filters = {name: shaped["filters"][name] for name in ("country", "sku")}
            intent = validate_intent(shaped, question, context, effective_task=effective, periods=periods)
            if perf_counter() >= deadline:
                raise IntentError("intent_deadline", retryable=True)
            response.intent = intent
            response.echoed_period = shaped["comparison_mention"] is not None and intent["comparison_mention"] is None
            response.error = None
        except IntentError as error:
            response.error = error
            attempt["error"] = error.diagnostic()
            if error.finish_reason:
                attempt["finish_reason"] = error.finish_reason
        finally:
            attempt["elapsed_ms"] = round((perf_counter() - began) * 1000)
            response.attempts.append(attempt)
        error = response.error
        if not error or not error.retryable or index == 2 or perf_counter() + error.delay >= deadline:
            break
        if error.delay:
            sleep(error.delay)
    return response
