"""The model intent wire contract and non-semantic normalization."""

from dataclasses import dataclass
import json
import re

from .queryspec import TASKS


CONTRACT_VERSION = 1
MAX_RESPONSE_BYTES = 65536
SCOPE_FIELDS = ("month", "country", "sku")
ISSUE_FIELDS = {
    "ambiguous_metric": ("task",), "ambiguous_entity": ("country", "sku"),
    "missing_product": ("sku",), "unclear_period": ("month",),
}
CAPABILITIES = (
    "refund_settlement", "return_original_order", "category", "channel", "sales_order_count",
    "trend", "country_ranking", "percentage", "year_over_year", "other",
)
DECISIONS = ("interpret", "clarify", "unsupported")
CORE = ("decision", "task", "filters", "comparison_mention", "issue")
FENCE = re.compile(r"\A\x60{3}(?:json)?[ \t]*\r?\n(.+?)\r?\n[ \t]*\x60{3}\Z", re.IGNORECASE | re.DOTALL)
SAFE_KEYS = set(CORE) | set(SCOPE_FIELDS) | {
    "op", "id", "mention", "reason", "field", "capability", "choices", "message", "content",
    "finish_reason", "sql", "query", "query_spec", "amount", "result", "tool_calls", "function_call",
}
NULL = {"type": "null"}
TEXT = {"type": "string", "minLength": 1}


class IntentError(ValueError):
    def __init__(self, code, stage="model_service", path="/", *, retryable=False, delay=0, finish_reason=None):
        super().__init__(code)
        self.stage = stage
        self.path = path
        self.retryable = retryable
        self.delay = delay
        self.finish_reason = finish_reason

    def diagnostic(self):
        return {"stage": self.stage, "code": str(self), "path": self.path}


@dataclass(frozen=True)
class ModelOutput:
    content: str
    finish_reason: str = "stop"


def object_schema(**fields):
    return {
        "type": "object", "properties": fields, "required": list(fields), "additionalProperties": False,
    }


def enumeration(values):
    return {"type": "string", "enum": list(values)}


def operation(field):
    actions = ("set",) if field == "month" else ("set", "clear")
    return {"anyOf": [object_schema(op=enumeration(("inherit",))),
                      object_schema(op=enumeration(actions), mention=TEXT)]}


INTENT_SCHEMA = object_schema(
    decision=enumeration(DECISIONS),
    task={"anyOf": [object_schema(op=enumeration(("inherit",))),
                    object_schema(op=enumeration(("set",)), id=enumeration(TASKS))]},
    filters=object_schema(**{field: operation(field) for field in SCOPE_FIELDS}),
    comparison_mention={"anyOf": [NULL, TEXT]},
    issue={"anyOf": [
        NULL,
        object_schema(reason=enumeration(ISSUE_FIELDS), field=enumeration(("task", *SCOPE_FIELDS))),
        object_schema(reason=enumeration(("unsupported_capability",)), capability=enumeration(CAPABILITIES)),
    ]},
)


class ObjectPairs(list):
    """Keep duplicate keys until their concrete field path can be checked."""


def materialize(value, stage, path=""):
    if isinstance(value, ObjectPairs):
        result = {}
        for key, item in value:
            child = path + "/" + (key if key in SAFE_KEYS else "*")
            if key in result:
                raise IntentError("duplicate_key", stage, child)
            result[key] = materialize(item, stage, child)
        return result
    if isinstance(value, list):
        return [materialize(item, stage, f"{path}/{index}") for index, item in enumerate(value)]
    return value


def reject_constant(value):
    raise ValueError("Non-JSON number")


def decode_json(text, stage):
    try:
        parsed, end = json.JSONDecoder(object_pairs_hook=ObjectPairs, parse_constant=reject_constant).raw_decode(text)
        result = materialize(parsed, stage)
    except IntentError:
        raise
    except (ValueError, RecursionError) as error:
        raise IntentError("invalid_json", stage, retryable=True) from error
    if text[end:].strip():
        raise IntentError("mixed_output", stage)
    return result


def wire_candidate(value):
    if not isinstance(value, ModelOutput):
        # Alternate callable clients can provide an already decoded candidate.
        return value, [], None
    reason = value.finish_reason
    if reason == "length":
        raise IntentError("incomplete", "completion", retryable=True, finish_reason=reason)
    if reason != "stop":
        raise IntentError("completion_stopped", "completion", finish_reason=reason)
    content = value.content
    if not isinstance(content, str):
        raise IntentError("invalid_type", "envelope", "/choices/0/message/content", retryable=True)
    try:
        size = len(content.encode("utf-8"))
    except UnicodeError as error:
        raise IntentError("invalid_json", "json_decode", retryable=True) from error
    if size > MAX_RESPONSE_BYTES:
        raise IntentError("response_too_large", "json_decode")
    repairs = []
    trimmed = content.strip()
    if trimmed.startswith("\ufeff"):
        trimmed = trimmed[1:].strip()
        repairs.append("strip_bom")
    fence = FENCE.fullmatch(trimmed)
    if fence:
        trimmed = fence[1].strip()
        repairs.append("unwrap_json_fence")
    elif trimmed and not trimmed.startswith(("{", "[")) and ("{" in trimmed or "\x60\x60\x60" in trimmed):
        raise IntentError("mixed_output", "json_decode")
    return decode_json(trimmed, "json_decode"), repairs, reason


def members(obj, fields, path):
    if not isinstance(obj, dict):
        raise IntentError("invalid_type", "structure", path or "/", retryable=not isinstance(obj, list))
    extra = obj.keys() - fields
    if extra:
        key = next(iter(sorted(extra & SAFE_KEYS)), "*")
        raise IntentError("unexpected_key", "structure", path + "/" + key)
    for key in fields:
        if key not in obj:
            raise IntentError("missing_key", "structure", path + "/" + key, retryable=True)


def permitted(value, values, path):
    if not isinstance(value, str):
        raise IntentError("invalid_type", "structure", path, retryable=True)
    if value not in values:
        raise IntentError("invalid_enum", "structure", path)


def phrase(value, path):
    if not isinstance(value, str) or not value.strip():
        raise IntentError("invalid_type", "structure", path, retryable=True)


def normalize_structure(raw, *, comparison_can_be_null=False):
    if not isinstance(raw, dict):
        members(raw, CORE, "")
    obj = dict(raw)
    repairs = []
    if obj.get("decision") == "interpret" and "issue" not in obj:
        obj["issue"] = None
        repairs.append("fill_issue_null")
    if obj.get("decision") == "interpret" and "comparison_mention" not in obj and comparison_can_be_null:
        obj["comparison_mention"] = None
        repairs.append("fill_comparison_null")
    members(obj, CORE, "")
    decision = obj["decision"]
    permitted(decision, DECISIONS, "/decision")

    task = obj["task"]
    task_op = task.get("op") if isinstance(task, dict) else None
    members(task, ("op", "id") if task_op == "set" else ("op",), "/task")
    permitted(task_op, ("inherit", "set"), "/task/op")
    if task_op == "set":
        permitted(task["id"], TASKS, "/task/id")

    filters = obj["filters"]
    members(filters, SCOPE_FIELDS, "/filters")
    for field in SCOPE_FIELDS:
        slot = filters[field]
        path = "/filters/" + field
        op = slot.get("op") if isinstance(slot, dict) else None
        members(slot, ("op", "mention") if op in ("set", "clear") else ("op",), path)
        permitted(op, ("inherit", "set") if field == "month" else ("inherit", "set", "clear"), path + "/op")
        if op != "inherit":
            phrase(slot["mention"], path + "/mention")

    comparison = obj["comparison_mention"]
    if comparison is not None:
        phrase(comparison, "/comparison_mention")

    issue = obj["issue"]
    if decision == "interpret":
        if issue is not None:
            # A genuine reason must never be silently dropped to authorize an answer.
            raise IntentError("inconsistent_issue", "structure", "/issue")
    else:
        clarification = decision == "clarify"
        members(issue, ("reason", "field") if clarification else ("reason", "capability"), "/issue")
        permitted(issue["reason"], ISSUE_FIELDS if clarification else ("unsupported_capability",), "/issue/reason")
        if clarification:
            permitted(issue["field"], ISSUE_FIELDS[issue["reason"]], "/issue/field")
        else:
            permitted(issue["capability"], CAPABILITIES, "/issue/capability")
    return obj, repairs
