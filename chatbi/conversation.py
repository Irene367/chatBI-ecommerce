"""Apply one action to an explicit, browser-owned ChatBI conversation."""

from contextlib import closing
from pathlib import Path
import re
from time import perf_counter

import duckdb

from .business_dictionary import COUNTRY_ALIASES
from .filter_language import (
    COUNTRY_CLEAR, NEGATED_FILTER, PRODUCT_NAME, SKU_CLEAR, SKU_MENTION, SKU_REFERENCE, UNSPECIFIED_CLEAR,
)
from .intents import MONTH_MENTION, detect_task, metric_clarification, resolve_month, unsupported_question
from .followup import (
    TASK_REFERENCE, is_comparison, matches_previous, period_evidence, resolve_query_month, scope_only, task_evidence,
)
from .model_intent import normalized, resolve_candidate
from .monthly import month_start, shift_month, validate_month
from .queryspec import TASKS, execute_task
from .warehouse import DEFAULT_DATABASE


DEFAULT_CONTEXT = {"month": "2010-02", "country": None, "sku": None}
UNSET = object()
COUNTRY_NAMES = "|".join(re.escape(name) for name in COUNTRY_ALIASES.values())
COUNTRY_MENTION = re.compile(
    "|".join(COUNTRY_ALIASES) + rf"|(?<![A-Za-z])(?:{COUNTRY_NAMES})(?![A-Za-z])",
    re.IGNORECASE,
)
COUNTRY_REQUEST = re.compile(r"(?:只看|仅看|改看|切到|国家(?:改为|设为|为|是))\s*([^，。！？；,?!]+)")
COUNTRY_EDIT = re.compile(
    r"(?:市场|国家)\s*(?:换(?:成|到|为)?|改(?:成|为)?|调到|切到|设为|限定为)"
    r"|调到|切到|换到|改看|只看|仅在|仅看|仅限"
)
COUNTRY_KEEP = re.compile(r"^\s*(?:继续)?(?:保留|照旧|不变|不动|继续用)")
COUNTRY_FIELD = re.compile(r"国家|市场")
SKU_FIELD = re.compile(r"商品|货号|SKU|这款|这件", re.IGNORECASE)
BARE_SKU = re.compile(r"[0-9][0-9a-zA-Z]*")


def normalize_context(value):
    if not isinstance(value, dict):
        raise ValueError("筛选条件格式无效。")
    context = {key: value.get(key, default) for key, default in DEFAULT_CONTEXT.items()}
    if any(item is not None and not isinstance(item, str) for item in context.values()):
        raise ValueError("月份、国家和 SKU 必须为文本或空值。")
    return context


def normalize_state(value, dashboard):
    if value is None:
        return {"context": normalize_context(dashboard), "task": None, "pending": None}
    if not isinstance(value, dict):
        raise ValueError("会话状态格式无效。")
    task = value.get("task")
    if task is not None and (not isinstance(task, str) or task not in TASKS):
        raise ValueError("会话的上一查询任务无效。")
    pending = value.get("pending")
    if pending is not None:
        if not isinstance(pending, dict):
            raise ValueError("待确认查询格式无效。")
        fields = pending.get("fields")
        pending_task = pending.get("task")
        if not isinstance(fields, list) or any(field not in (*DEFAULT_CONTEXT, "task") for field in fields):
            raise ValueError("待确认字段无效。")
        if pending_task is not None and (not isinstance(pending_task, str) or pending_task not in TASKS):
            raise ValueError("待确认任务无效。")
        options = pending.get("sku_options", [])
        if not isinstance(options, list) or any(
            not isinstance(option, dict) or not isinstance(option.get("sku"), str)
            or not isinstance(option.get("name"), str) for option in options
        ):
            raise ValueError("待确认商品选项无效。")
        pending = {"context": normalize_context(pending.get("context")), "task": pending_task, "fields": fields}
        if options:
            pending["sku_options"] = [{"sku": option["sku"], "name": option["name"]} for option in options]
    return {"context": normalize_context(value.get("context")), "task": task, "pending": pending}


def action_result(state, status, message=None, **details):
    result = {"status": status, "context": state["context"], "state": state, **details}
    if message:
        result["message"] = message
    return result


def matching_skus(text, database):
    with closing(duckdb.connect(str(database), read_only=True)) as connection:
        return connection.execute(
            """
            WITH candidates AS (
                SELECT stock_code, description, upper(stock_code) = upper(?) AS exact_code
                FROM dim_product
                WHERE upper(stock_code) = upper(?) OR upper(description) = upper(?)
            )
            SELECT stock_code, description FROM candidates
            WHERE exact_code OR NOT EXISTS (SELECT 1 FROM candidates WHERE exact_code)
            ORDER BY stock_code
            """,
            [text, text, text],
        ).fetchall()


def country_override(question, required, database):
    question = PRODUCT_NAME.sub("", question)
    aliases = {**COUNTRY_ALIASES, **{country.lower(): country for country in COUNTRY_ALIASES.values()}}
    countries = {aliases[item.group().lower()] for item in COUNTRY_MENTION.finditer(question)}
    clear = COUNTRY_CLEAR.search(question)
    if len(countries) > 1 or (clear and countries) or (countries and re.search(r"排除|不要看|不看", question)):
        return UNSET, "请明确要查看的一个国家，或选择全市场。"
    if clear:
        return None, None
    if countries:
        return countries.pop(), None

    query = COUNTRY_REQUEST.search(question)
    candidate = query[1].strip().rstrip("呢吧 ") if query else question.strip(" 呢吧？！。?!") if required else ""
    if candidate and not MONTH_MENTION.search(candidate) and not (SKU_MENTION.search(candidate) or BARE_SKU.fullmatch(candidate) or SKU_REFERENCE.search(candidate)):
        matched = lookup_country(candidate, database)
        if matched is not None:
            return matched, None
        return UNSET, "请指定一个数据中可查的国家，例如英国，或说「不限国家」。"
    return (UNSET, "请确认要查询的国家。") if required else (UNSET, None)


def named_country_edit(question):
    text = PRODUCT_NAME.sub("", question)
    for edit in COUNTRY_EDIT.finditer(text):
        offset = edit.end()
        offset += len(text[offset:]) - len(text[offset:].lstrip())
        country = COUNTRY_MENTION.match(text, offset)
        if country:
            return country.group(), text[edit.start():country.end()]
    return None


def lookup_country(candidate, database):
    with closing(duckdb.connect(str(database), read_only=True)) as connection:
        matched = connection.execute(
            "SELECT DISTINCT country FROM fact_sales WHERE lower(country) = lower(?)", [candidate]
        ).fetchall()
    return matched[0][0] if len(matched) == 1 else None


def sku_override(question, required, database):
    mentioned = {match[1].upper() for match in SKU_MENTION.finditer(question)}
    name = PRODUCT_NAME.search(question)
    bare = question.strip(" 呢吧？！。?!")
    if len(mentioned) > 1 or (mentioned and name) or ((mentioned or name) and SKU_CLEAR.search(question)):
        return UNSET, "请明确一个商品 SKU，或选择全部商品。", []
    if SKU_CLEAR.search(question):
        return None, None, []
    if mentioned:
        candidate = mentioned.pop()
    elif name:
        candidate = name[1].strip().rstrip("呢吧 ")
    elif BARE_SKU.fullmatch(bare):
        candidate = bare
    elif required and bare and not SKU_REFERENCE.search(question):
        candidate = bare
    else:
        return (UNSET, "请从排行选择商品，或输入唯一 SKU。", []) if required else (UNSET, None, [])
    matches = matching_skus(candidate, database)
    if len(matches) == 1:
        return matches[0][0], None, []
    options = [{"sku": key, "name": name or key} for key, name in matches]
    return UNSET, "请从排行选择商品，或输入唯一 SKU。", options


def month_override(question, current, required):
    if MONTH_MENTION.search(question):
        return resolve_month(question, current)
    if re.search(r"(?:改看|改成|换成|换到|只看)\s*上个?月", question):
        anchor = month_start(current)
        if anchor:
            return shift_month(anchor, -1).isoformat()[:7], None
    if required:
        return current, "请确认要分析的月份，例如 2010 年 2 月。"
    return current, None


def submit_plan(state, context, task, database, *, retry_spec=None):
    result = execute_task(task, context, database, retry_spec=retry_spec)
    spec = result.pop("query_spec", None)
    description = result.pop("metric_definition", None)
    if result["status"] in ("answer", "no_data"):
        state = {"context": result["context"], "task": task, "pending": None}
    details = {
        "query_context": result["context"], "query": TASKS[task], "result": result,
    }
    if spec is not None:
        details.update(query_spec=spec, metric_definition=description)
    if result["status"] == "query_error":
        details["retry"] = {"context": context, "task": task, "query_spec": spec}
    return action_result(state, result["status"], **details)


def ask(state, question, database):
    unsupported = unsupported_question(question)
    if unsupported:
        return action_result(state, "unsupported", unsupported)
    pending = state["pending"]
    candidate = {**(pending["context"] if pending else state["context"])}
    required = set(pending["fields"]) if pending else set()
    task = pending["task"] if pending else state["task"]
    issues = {}
    options = []

    if not pending or "month" in required:
        resolved_month, error = month_override(question, candidate["month"], "month" in required)
        if error:
            issues["month"] = error
        else:
            candidate["month"] = resolved_month
    if not pending or "country" in required:
        country, error = country_override(question, "country" in required, database)
        if error:
            issues["country"] = error
        elif country is not UNSET:
            candidate["country"] = country
    if not pending or "sku" in required:
        sku, error, options = sku_override(question, "sku" in required, database)
        if error:
            issues["sku"] = error
        elif sku is not UNSET:
            candidate["sku"] = sku

    detected = detect_task(question) if not pending or "task" in required else None
    if detected:
        task = detected
    needs_product = SKU_REFERENCE.search(question) or (
        task and TASKS[task]["kind"] != "ranking" and "其中" in question and state["task"] == "ranking"
    )
    if not candidate["sku"] and needs_product:
        issues.setdefault("sku", "请从排行选择商品，或输入唯一 SKU。")
    ambiguous_metric = metric_clarification(question) if not detected and (not pending or "task" in required) else None
    if ambiguous_metric or not task:
        task = None
        issues["task"] = ambiguous_metric or "你想查看净销售额、毛销售额、退货冲减额，还是退货对净额的影响？"
    elif not pending and not detected and candidate == state["context"]:
        has_scope_words = any(pattern.search(question) for pattern in (
            MONTH_MENTION, COUNTRY_MENTION, COUNTRY_CLEAR, SKU_MENTION, SKU_CLEAR, SKU_REFERENCE, PRODUCT_NAME,
        ))
        if not has_scope_words and not re.search(r"再查|重查|重新查|继续|同样|重算", question):
            return action_result(state, "clarify", "请说明要修改的筛选条件，或指定要查询的指标。")

    if issues:
        return clarify(state, candidate, task, issues, options)
    return submit_plan(state, candidate, task, database)


def clarify(state, context, task, issues, options):
    draft = {"context": context, "task": task, "fields": list(issues)}
    if options:
        draft["sku_options"] = options
    return action_result({**state, "pending": draft}, "clarify", " ".join(issues.values()), sku_options=options)


FIELD_PROMPTS = {
    "month": "请确认查询月份，例如 2010 年 2 月。",
    "country": "请选择一个数据中可查的国家，或说「不限国家」。",
    "sku": "请从排行选择商品，或输入唯一 SKU。",
    "task": "请确认要查询的指标，例如毛销售额、净销售额或退货冲减额。",
}
CAPABILITY_PROMPTS = {
    "refund_settlement": "当前可查退货发票日期和金额，缺少退款到账结果。",
    "return_original_order": "当前可查退货发票日期和金额，缺少退货与原订单的关联。",
    "category": "当前可以按商品 SKU 和国家查询，原数据缺少品类。",
    "channel": "当前可以按商品 SKU 和国家查询，原数据缺少渠道。",
    "sales_order_count": "本版问数支持毛销售额、净销售额和退货冲减额。",
    "trend": "当前支持单月金额和相邻月份的比较。",
    "country_ranking": "当前支持按 SKU 排行，国家可作为筛选。",
    "percentage": "当前可查本月与上月的金额差额。",
    "year_over_year": "当前支持所选月份与上一个自然月的环比。",
    "other": "当前可查单月销售额、净额拆解、退货环比和商品拖累排行。",
}
MODEL_LIMITS = (
    (re.compile(r"趋势|走势"), "trend"),
    (re.compile(r"(?:哪些|哪几个|排行|排名).{0,8}国家|国家.{0,8}(?:排行|排名)"), "country_ranking"),
    (re.compile(r"百分比|环比比例|环比增幅|环比降幅"), "percentage"),
)


def comparison_issue(mention, current, task):
    if mention is None:
        return None
    start = month_start(current)
    if not start or current == "0001-01":
        return FIELD_PROMPTS["month"]
    if task and not is_comparison(task):
        return "请确认要查单月金额还是两个月的差额。"
    if not matches_previous(mention, current):
        baseline = shift_month(start, -1).isoformat()[:7]
        return f"当前支持相邻月份环比。{current} 的比较期为 {baseline}，请确认。"
    return None


def filter_instruction(name, question, context):
    """Use only positively scoped text to change the provider's operation."""
    text = PRODUCT_NAME.sub("", question)
    field_words = COUNTRY_FIELD if name == "country" else SKU_FIELD
    entity = COUNTRY_MENTION if name == "country" else SKU_MENTION
    for clause in re.split(r"[，,。；;！？?!]", text):
        if NEGATED_FILTER.search(clause) and (field_words.search(clause) or entity.search(clause)):
            return None, clause.strip(), "请明确要包含的范围。"

    if name == "country":
        mentions = list(COUNTRY_MENTION.finditer(text))
        countries = {COUNTRY_ALIASES.get(match.group(), match.group()).casefold() for match in mentions}
        clear = COUNTRY_CLEAR.search(text)
        edit = named_country_edit(question)
        if len(countries) > 1 or (clear and edit):
            return None, text, "请明确一个国家，或选择全市场。"
        if clear:
            return {"op": "clear", "mention": clear.group()}, clear.group(), None
        if edit:
            target, span = edit
            return {"op": "set", "mention": target}, span, None
        for match in mentions:
            keep = COUNTRY_KEEP.match(text[match.end():])
            value = COUNTRY_ALIASES.get(match.group(), match.group())
            if keep and value.casefold() == (context["country"] or "").casefold():
                return {"op": "inherit"}, text[match.start():match.end() + keep.end()], None
        return None, None, None

    codes = {match[1].upper(): match for match in SKU_MENTION.finditer(text)}
    product_name = PRODUCT_NAME.search(question)
    clear = SKU_CLEAR.search(text)
    if len(codes) > 1 or (codes and product_name) or (clear and (codes or product_name)):
        return None, text, "请明确一个商品 SKU，或选择全部商品。"
    if clear:
        return {"op": "clear", "mention": clear.group()}, clear.group(), None
    if codes:
        match = next(iter(codes.values()))
        return {"op": "set", "mention": match[1]}, match.group(), None
    if product_name:
        return {"op": "set", "mention": product_name[1].strip()}, product_name.group(), None
    reference = SKU_REFERENCE.search(text)
    if reference:
        return {"op": "inherit"}, reference.group(), None
    return None, None, None


def bind_model_filter(name, question, proposed, context, pending, database):
    instruction, evidence, issue = filter_instruction(name, question, context)
    operation = instruction or proposed
    options = []
    value = context[name]
    required = pending is not None and name in pending["fields"]
    if not issue:
        if operation["op"] == "inherit":
            if required or (name == "sku" and evidence and value is None):
                issue = FIELD_PROMPTS[name]
                if name == "sku" and pending:
                    options = pending.get("sku_options", [])
        elif operation["op"] == "clear":
            if instruction:
                value = None
            else:
                issue = FIELD_PROMPTS[name]
        elif name == "country":
            mention = operation["mention"]
            value, _ = country_override(mention, False, database)
            if value is UNSET:
                value = lookup_country(mention.strip(), database)
            if value is None:
                issue = FIELD_PROMPTS[name]
        else:
            mention = operation["mention"]
            sku = SKU_MENTION.search(mention) or PRODUCT_NAME.search(mention)
            matches = matching_skus(sku[1] if sku else mention.strip(), database)
            if len(matches) == 1:
                value = matches[0][0]
            else:
                issue = FIELD_PROMPTS[name]
                options = [{"sku": code, "name": label or code} for code, label in matches]

    action = "clarify" if issue else operation["op"]
    trace = {
        "proposed": proposed,
        "operation": action,
        "aligned": operation,
        "evidence": evidence,
        "source": "question" if evidence else "model" if action == "set" else "session",
        "value": context[name] if issue else value,
        "issue": issue,
    }
    return value, issue, options, trace


def apply_model_intent(state, question, intent, database, *, periods, filter_alignment, task_issue=None):
    if intent["decision"] == "unsupported":
        return action_result(state, "unsupported", CAPABILITY_PROMPTS[intent["issue"]["capability"]])
    filter_text = PRODUCT_NAME.sub("", question)
    if UNSPECIFIED_CLEAR.search(filter_text) and not (COUNTRY_CLEAR.search(filter_text) or SKU_CLEAR.search(filter_text)):
        return action_result(state, "clarify", "要撤掉国家筛选，还是商品筛选？")

    pending = state["pending"]
    candidate = {**(pending["context"] if pending else state["context"])}
    task = pending["task"] if pending else state["task"]
    required = set(pending["fields"]) if pending else set()
    issues = {"month": periods.issue} if periods.issue else {}
    options = []

    if task_issue:
        task = None
        issues["task"] = task_issue
    elif not pending or "task" in required:
        if intent["task"]["op"] == "set":
            task = intent["task"]["id"]
        ambiguous = metric_clarification(question) if intent["task"]["op"] == "inherit" else None
        if ambiguous or not task:
            task = None
            issues["task"] = ambiguous or FIELD_PROMPTS["task"]

    anchor = candidate["month"]
    for name, operation in intent["filters"].items():
        if pending and name not in required:
            if name != "month":
                filter_alignment[name] = {
                    "proposed": operation, "operation": "inherit", "aligned": {"op": "inherit"},
                    "value": candidate[name], "source": "pending", "evidence": None, "issue": None,
                }
            continue
        if name == "month":
            if operation["op"] != "inherit":
                month, error = resolve_query_month(operation["mention"], anchor)
                if error:
                    issues[name] = error
                else:
                    candidate[name] = month
            elif name in required and not (periods.baseline and not periods.issue):
                issues[name] = FIELD_PROMPTS[name]
            continue
        value, issue, choices, trace = bind_model_filter(name, question, operation, candidate, pending, database)
        filter_alignment[name] = trace
        if issue:
            issues[name] = issue
            if name == "sku":
                options = choices
        else:
            candidate[name] = value

    sku_filter = filter_alignment.get("sku", {})
    if not candidate["sku"] and sku_filter.get("operation") != "clear" and (
        SKU_REFERENCE.search(PRODUCT_NAME.sub("", question))
        or ("其中" in question and state["task"] == "ranking" and task != "ranking")
    ):
        issues.setdefault("sku", FIELD_PROMPTS["sku"])

    if intent["decision"] == "clarify":
        field = intent["issue"]["field"]
        aligned_filter = filter_alignment.get(field, {})
        resolved = aligned_filter.get("evidence") and not aligned_filter.get("issue")
        if (not pending or field in required) and not resolved:
            issues.setdefault(field, FIELD_PROMPTS[field])
            if field == "task":
                task = None

    if "month" not in issues:
        boundary = validate_month(candidate)
        if boundary and boundary["status"] == "out_of_range":
            message = boundary["message"]
            if candidate["month"] == "2011-12":
                message = "2011-12 数据只到 12 月 9 日。" + message
            return action_result(state, "out_of_range", message, query_context=candidate)
        if not pending or "month" in required:
            issue = comparison_issue(intent["comparison_mention"], candidate["month"], task)
            if issue:
                issues["month"] = issue
    if issues:
        return clarify(state, candidate, task, issues, options)
    return submit_plan(state, candidate, task, database)


def ask_model(state, question, database, intent_model, dashboard=None):
    started = perf_counter()
    intent = None
    candidate_task = None
    candidate_periods = None
    candidate_filters = None
    task_override = None
    filter_alignment = {}
    periods = period_evidence(question)
    recovery = {"recovery": "not_called", "attempts": []}
    pending = state["pending"]
    context = pending["context"] if pending else state["context"]
    prior_task = pending["task"] if pending else state["task"]
    edit = scope_only(question)
    allows_task_change = not pending or "task" in pending["fields"]
    provenance = "model"
    implicit_echo = False
    unsupported = unsupported_question(question) or next(
        (CAPABILITY_PROMPTS[name] for pattern, name in MODEL_LIMITS if pattern.search(question)), None
    )
    if unsupported:
        result = action_result(state, "unsupported", unsupported)
    elif edit and (not pending or edit[0] in pending["fields"]):
        name, operation = edit
        provenance = "scope_only"
        intent = {
            "decision": "interpret", "task": {"op": "inherit"},
            "filters": {field: operation if field == name else {"op": "inherit"} for field in DEFAULT_CONTEXT},
            "comparison_mention": None, "issue": None,
        }
        result = apply_model_intent(state, question, intent, database, periods=periods, filter_alignment=filter_alignment)
    elif not context["sku"] and SKU_REFERENCE.search(question) and not (
        SKU_MENTION.search(question) or PRODUCT_NAME.search(question) or SKU_CLEAR.search(question)
    ):
        task = detect_task(question) or (pending["task"] if pending else state["task"])
        fields = {name: FIELD_PROMPTS[name] for name in pending["fields"]} if pending else {}
        fields["sku"] = FIELD_PROMPTS["sku"]
        if not task:
            fields["task"] = FIELD_PROMPTS["task"]
        result = clarify(state, context, task, fields, pending.get("sku_options", []) if pending else [])
    else:
        topic = "net_sales_change" if dashboard else None
        reference = TASK_REFERENCE.search(question)
        task_question = TASK_REFERENCE.sub("", question) if reference else question
        evidenced_task, task_issue = task_evidence(task_question, topic, periods)
        inherits_task = bool(reference and not evidenced_task and not task_issue)
        if not allows_task_change:
            evidenced_task = task_issue = None
        model_state = {**state, "dashboard": {"topic": topic, "context": dashboard}}
        resolved = resolve_candidate(
            intent_model, question, model_state, context, evidenced_task, prior_task,
            started=started, periods=periods, preserve_task=inherits_task or not allows_task_change,
        )
        candidate_task = resolved.candidate_task
        candidate_periods = {"current": resolved.candidate_month, "baseline": resolved.candidate_comparison}
        candidate_filters = resolved.candidate_filters
        recovery = resolved.diagnostics()
        if resolved.error:
            error = resolved.error
            message = (
                "暂时无法解析问句，请按原条件重试。" if error.retryable
                else "问数条件或模型输出未通过校验，请重新表述要查询的指标或筛选。"
            )
            result = action_result(
                state, "intent_error", message, intent_error_code=str(error),
                intent_diagnostic=error.diagnostic(), retryable=error.retryable,
            )
        else:
            intent = resolved.intent
            implicit_echo = resolved.echoed_period
            if intent["decision"] != "unsupported":
                if evidenced_task:
                    provenance = "task_evidence"
                    replacement = {"op": "set", "id": evidenced_task}
                elif inherits_task:
                    provenance = "task_reference"
                    replacement = {"op": "inherit"}
                else:
                    replacement = intent["task"]
                if replacement != intent["task"]:
                    task_override = {"from": intent["task"], "to": replacement, "reason": provenance}
                    intent = {**intent, "task": replacement}
                if intent["decision"] == "clarify":
                    field = intent["issue"]["field"]
                    has_task_evidence = evidenced_task or (inherits_task and prior_task)
                    has_month_evidence = not periods.issue and (periods.current or periods.baseline)
                    if (field == "task" and has_task_evidence) or (field == "month" and has_month_evidence):
                        intent = {**intent, "decision": "interpret", "issue": None}
            result = apply_model_intent(state, question, intent, database, periods=periods,
                                        filter_alignment=filter_alignment, task_issue=task_issue)
    for name, trace in filter_alignment.items():
        trace["candidate"] = candidate_filters[name] if candidate_filters else None
    country = filter_alignment.get("country")
    country_correction = None
    if country and country["operation"] == "set" and country["proposed"] != country["aligned"]:
        country_correction = {"from": country["proposed"], "to": country["aligned"]}
    spec = result.get("query_spec")
    alignment = {
        "candidate_task": candidate_task, "task_source": provenance,
        "task_confirmed": result["state"]["task"] if spec and result["status"] in ("answer", "no_data") else None,
        "period_source": (
            "explicit" if spec and spec["previous_month"] and intent and intent["comparison_mention"]
            else "default_previous_month" if spec and spec["previous_month"]
            else "single_month" if spec else None
        ),
        "implicit_period_echo": implicit_echo,
        "task_override": task_override,
        "country_override": country_correction,
        "filters": filter_alignment,
        "candidate_filters": candidate_filters,
        "task_reference": reference.group() if provenance == "task_reference" else None,
        "periods": {
            "evidence": {"current": periods.current, "baseline": periods.baseline, "issue": periods.issue},
            "candidate": candidate_periods,
            "aligned": {
                "current": (spec or {}).get("context", {}).get("month"),
                "baseline": (spec or {}).get("previous_month"),
            },
        },
    }
    return {
        **result, "intent_source": "model", "intent": intent, "alignment": alignment, "intent_recovery": recovery,
        "intent_elapsed_ms": round((perf_counter() - started) * 1000),
    }

def apply_filter(state, field, value):
    pending = state["pending"]
    if pending:
        pending = {
            **pending,
            "context": {**pending["context"], field: value},
            "fields": [item for item in pending["fields"] if item != field],
        }
        if field == "sku":
            pending.pop("sku_options", None)
    updated = {**state, "context": {**state["context"], field: value}, "pending": pending}
    return action_result(updated, "selection_applied")


def handle_chat(body, database: Path = DEFAULT_DATABASE, *, intent_model=None):
    if not isinstance(body, dict):
        raise ValueError("会话请求必须是 JSON 对象。")
    state = normalize_state(body.get("state"), body.get("dashboard", DEFAULT_CONTEXT))
    action = body.get("action")
    try:
        if action == "ask":
            question = body.get("question")
            if not isinstance(question, str) or not question.strip() or len(question) > 600:
                raise ValueError("请输入 1 至 600 字的问数内容。")
            question = question.strip()
            if intent_model is not None:
                dashboard = normalize_context(body.get("dashboard", DEFAULT_CONTEXT))
                return ask_model(state, question, database, intent_model, dashboard)
            return {**ask(state, question, database), "intent_source": "rule"}
        if action == "select_sku":
            sku = body.get("sku")
            if not isinstance(sku, str) or not sku:
                raise ValueError("请选择有效的商品 SKU。")
            matches = matching_skus(sku, database)
            if len(matches) != 1 or matches[0][0].upper() != sku.upper():
                return action_result(state, "clarify", "请选择可查的唯一商品 SKU。")
            return apply_filter(state, "sku", matches[0][0])
        if action == "remove_filter":
            field = body.get("field")
            if field not in ("country", "sku"):
                raise ValueError("可移除的筛选为国家或 SKU。")
            return apply_filter(state, field, None)
        if action == "retry":
            plan = body.get("plan")
            if not isinstance(plan, dict) or not isinstance(plan.get("task"), str) or plan["task"] not in TASKS:
                raise ValueError("缺少可重试的查询。")
            return submit_plan(
                state, normalize_context(plan.get("context")), plan["task"], database, retry_spec=plan.get("query_spec"),
            )
    except duckdb.Error:
        return action_result(state, "query_error", "暂时无法读取筛选数据，请按原条件重试。", retry_action=body.get("action"))
    raise ValueError("未识别的会话操作。")
