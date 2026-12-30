"""Check Spec 11 filter decisions against unchanged G-series gold."""

import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from chatbi.conversation import handle_chat
from chatbi.queryspec import execute_task
from test_model_intent import proposal, set_value


EVAL = Path(__file__).resolve().parents[1] / "evaluation"
CASES = {case["id"]: case for case in json.loads((EVAL / "generalization-cases.json").read_text(encoding="utf-8"))["cases"]}
GOLD = json.loads((EVAL / "generalization-gold.json").read_text(encoding="utf-8"))["results"]


class FilterAlignmentTests(TestCase):
    def gold_answer(self, case_id, number, candidate, field, operation):
        case = CASES[case_id]
        step = case["steps"][number - 1]
        expected = step["expected"]
        ref = GOLD[f"{case_id}.{number}"]
        with patch("chatbi.conversation.execute_task", wraps=execute_task) as sql:
            reply = handle_chat({"action": "ask", "question": step["text"], "state": expected["before"],
                                 "dashboard": case["dashboard"]}, intent_model=Mock(return_value=candidate))
            sql.assert_called_once()
        self.assertEqual(reply["status"], "answer")
        self.assertEqual(reply["state"], expected["after"])
        self.assertEqual(reply["query_spec"], {
            "version": 1, "currency": "GBP", "context": expected["context"], **expected["query_spec"],
        })
        if "value" in ref:
            self.assertEqual(reply["result"]["value"], ref["value"])
        else:
            spec = reply["query_spec"]
            self.assertEqual(reply["result"]["primary"]["amount"], ref["delta"])
            for period in ("previous", "current"):
                self.assertEqual(reply["result"][period][spec["metric"]], ref[period])
        self.assertEqual(reply["alignment"]["filters"][field]["operation"], operation)
        return reply

    def test_clear_sku_recovers_from_inherit(self):
        for candidate in (proposal("net_sales"), proposal("net_sales", sku={"op": "clear", "mention": "所有货号都纳入"})):
            with self.subTest(candidate=candidate):
                answer = self.gold_answer("G03", 3, candidate, "sku", "clear")
                self.assertEqual(answer["alignment"]["filters"]["country"]["operation"], "inherit")

    def test_market_clear_uses_full_instruction_after_no_data(self):
        for candidate in (proposal(), proposal(country={"op": "clear", "mention": "市场限制"})):
            with self.subTest(candidate=candidate):
                answer = self.gold_answer("G09", 2, candidate, "country", "clear")
                self.assertEqual(answer["alignment"]["filters"]["country"]["evidence"], "撤掉市场限制")
        self.gold_answer("G09", 3, proposal("net_sales"), "country", "inherit")

    def test_change_country_overrides_clear_and_inherit(self):
        for operation in (None, set_value("法国"), {"op": "clear", "mention": "此次调到法国"}):
            with self.subTest(operation=operation):
                candidate = proposal("return_delta", month=set_value("2011 年 2 月"), country=operation)
                self.gold_answer("G11", 2, candidate, "country", "set")

    def test_current_sku_reference_inherits_selected_code(self):
        for operation in (None, set_value("货号"), set_value("20725")):
            with self.subTest(operation=operation):
                answer = self.gold_answer("G12", 4, proposal("net_sales", sku=operation), "sku", "inherit")
                self.assertEqual(answer["alignment"]["filters"]["sku"]["candidate"]["op"],
                                 "set" if operation else "inherit")
        clarified = proposal("net_sales", decision="clarify",
                             issue={"reason": "missing_product", "field": "sku"})
        self.gold_answer("G12", 4, clarified, "sku", "inherit")

    def test_conflicts_missing_referent_and_unscoped_clear_never_query(self):
        scope = {"month": "2010-09", "country": "France", "sku": None}
        state = {"context": scope, "task": "net_sales", "pending": None}
        with patch("chatbi.conversation.execute_task") as sql:
            for question, field in (
                ("不限国家但只看法国，查本期净额。", "country"),
                ("只查 SKU 22423 和 SKU 20725 的净销售额。", "sku"),
                ("用当前货号算本月净销售额。", "sku"),
                ("不要看法国，查本月净销售额。", "country"),
                ("撤掉限制，继续算这个金额。", None),
            ):
                with self.subTest(question=question):
                    result = handle_chat({"action": "ask", "question": question, "state": state, "dashboard": scope},
                                         intent_model=Mock(return_value=proposal("net_sales")))
                    self.assertEqual(result["status"], "clarify")
                    self.assertNotIn("query_spec", result)
                    self.assertEqual(result["state"]["context"], scope)
                    self.assertEqual(result["state"]["task"], "net_sales")
                    if field:
                        self.assertIn(field, result["state"]["pending"]["fields"])
            sql.assert_not_called()

    def test_no_filter_action_from_model_without_user_evidence(self):
        scope = {"month": "2010-09", "country": "France", "sku": "22423"}
        state = {"context": scope, "task": "net_sales", "pending": None}
        with patch("chatbi.conversation.execute_task") as sql:
            for question, model, status in (
                ("这个市场限制下的净销售额是多少？",
                 proposal("net_sales", country={"op": "clear", "mention": "市场限制"}), "clarify"),
                ("使用当前货号查本月净额。", proposal("net_sales", sku=set_value("20725")), "intent_error"),
                ("使用当前货号查本月净额。", proposal("net_sales", country=set_value("美国")), "intent_error"),
            ):
                with self.subTest(question=question, model=model):
                    answer = handle_chat({"action": "ask", "question": question, "state": state, "dashboard": scope},
                                         intent_model=Mock(return_value=model))
                    self.assertEqual(answer["status"], status)
                    self.assertEqual(answer["context"], scope)
                    self.assertNotIn("query_spec", answer)
            sql.assert_not_called()
