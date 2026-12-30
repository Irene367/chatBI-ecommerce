"""Exercise conversation state and queries against the Retail gold."""

import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from chatbi.conversation import handle_chat
from chatbi.warehouse import DEFAULT_DATABASE


EVAL = Path(__file__).resolve().parents[1] / "evaluation"
CASES = {case["id"]: case for case in json.loads((EVAL / "cases.json").read_text(encoding="utf-8"))["cases"]}
GOLD = json.loads((EVAL / "gold.json").read_text(encoding="utf-8"))["results"]


class ConversationAcceptance(TestCase):
    @classmethod
    def setUpClass(cls):
        if not DEFAULT_DATABASE.is_file():
            raise RuntimeError("Build the Retail warehouse with python -m chatbi build before running tests.")

    def advance(self, state=None, dashboard=None, **event):
        return handle_chat({"state": state, "dashboard": dashboard or CASES["F02"]["dashboard"], **event})

    def run_case(self, case_id):
        case = CASES[case_id]
        state = None
        replies = []
        for count, step in enumerate(case["steps"], 1):
            with self.subTest(case=case_id, step=count):
                action = step["action"]
                action_field = {"ask": "text", "select_sku": "sku", "remove_filter": "field"}[action]
                request_field = "question" if action == "ask" else action_field
                reply = self.advance(state, case["dashboard"], action=action, **{request_field: step[action_field]})
                state = reply["state"]
                replies.append(reply)
                expected = step["expected"]
                self.assertEqual(reply["status"], expected["status"], reply)
                self.assertEqual(state["context"], expected["context"])
                if action != "ask":
                    self.assertNotIn("result", reply)
                    self.assertNotIn("query_spec", reply)
                    continue
                result = reply["result"]
                self.assertEqual(reply["query_context"], expected["context"])
                reference = expected["reference"]
                gold = GOLD[f"{case_id}.{count}"]
                self.assertEqual(result["kind"], reference["kind"])
                kind = reference["kind"]
                expected_spec = {
                    "version": 1,
                    "kind": kind,
                    "metric": reference.get("metric", "net_sales"),
                    "focus": {"metric": gold.get("metric"), "ranking": "net_delta", "breakdown": "return_impact"}[kind],
                    "context": expected["context"],
                    "previous_month": None if kind == "metric" else "2010-01",
                    "by": reference.get("by"),
                    "currency": "GBP",
                }
                self.assertEqual(reply["query_spec"], expected_spec)
                self.assertTrue(reply["metric_definition"])
                if result["kind"] == "ranking":
                    self.assertEqual(
                        [{key: row[key] for key in ("key", "previous", "current", "delta")} for row in result["rows"]],
                        gold["rows"],
                    )
                elif result["kind"] == "breakdown":
                    self.assertEqual(result["primary"]["field"], "return_impact")
                    self.assertEqual(result["primary"]["amount"], gold["return_impact"])
                    self.assertIn("抵消", result["primary"]["summary"])
                    self.assertIn("上月退货冲减额减去本月退货冲减额", reply["metric_definition"])
                    for period in ("current", "previous"):
                        self.assertEqual(result[period]["return_deduction"], gold[period]["return_deduction"])
                else:
                    self.assertEqual(result["metric"], gold["metric"])
                    self.assertEqual(result["value"], gold["value"])
        return replies

    def test_f02_select_sku_and_keep_return_impact_on_uk_follow_up(self):
        original = self.run_case("F02")[-1]
        follow = self.advance(original["state"], action="ask", question="只看英国呢？")
        self.assertEqual(follow["status"], "answer")
        self.assertEqual(follow["query"], original["query"])
        self.assertEqual(follow["query_context"], {"month": "2010-02", "country": "United Kingdom", "sku": "85123A"})
        self.assertEqual(follow["result"]["previous_month"], "2010-01")
        self.assertEqual(follow["result"]["primary"]["amount"], "25.20")
        self.assertIsNone(original["query_context"]["country"])
        self.assertEqual(original["result"]["primary"]["amount"], "7.50")
        self.assertIsNone(original["query_spec"]["context"]["country"])
        self.assertEqual(follow["query_spec"], {
            **original["query_spec"], "context": {**original["query_spec"]["context"], "country": "United Kingdom"},
        })

    def test_f03_only_replaces_country_for_single_month_net_sales(self):
        self.run_case("F03")

    def test_f04_only_replaces_month_and_preserves_history(self):
        first, second = self.run_case("F04")
        self.assertEqual(first["query_context"]["month"], "2010-02")
        self.assertEqual(second["query_context"]["month"], "2010-01")
        repeated = self.advance(second["state"], action="ask", question="还是 2010 年 1 月呢？")
        self.assertEqual(repeated["result"]["value"], second["result"]["value"])

    def test_f05_clear_country_does_not_restore_dashboard_country(self):
        self.run_case("F05")

    def test_b01_clarifies_product_and_resumes_after_selection(self):
        first = self.advance(action="ask", question="哪些商品拖累最大？")
        shorthand = self.advance(first["state"], action="ask", question="这款呢？")
        self.assertEqual(shorthand["status"], "clarify")
        self.assertIsNone(shorthand["state"]["context"]["sku"])
        self.assertNotIn("query_spec", shorthand)
        clarification = self.advance(first["state"], action="ask", question="这款的退货冲减额是多少？")
        self.assertEqual(clarification["status"], "clarify")
        self.assertEqual(clarification["state"]["task"], "ranking")
        self.assertIsNone(clarification["state"]["context"]["sku"])
        selected = self.advance(clarification["state"], action="select_sku", sku="85123A")
        self.assertEqual(selected["status"], "selection_applied")
        resumed = self.advance(selected["state"], action="ask", question="继续")
        self.assertEqual(resumed["status"], "answer")
        self.assertEqual(resumed["result"]["value"], "55.40")
        self.assertEqual(resumed["query_context"]["sku"], "85123A")

    def test_country_only_first_turn_waits_for_an_indicator(self):
        first = self.advance(action="ask", question="只看英国呢？")
        self.assertEqual(first["status"], "clarify")
        self.assertIsNone(first["state"]["context"]["country"])
        next_turn = self.advance(first["state"], action="ask", question="本月净销售额多少？")
        self.assertEqual(next_turn["status"], "answer")
        self.assertEqual(next_turn["query_context"]["country"], "United Kingdom")

    def test_pending_modification_does_not_apply_partial_changes(self):
        initial = self.advance(action="ask", question="本月净销售额多少？")
        pending = self.advance(initial["state"], action="ask", question="只看英国 13 月的净销售额")
        self.assertEqual(pending["status"], "clarify")
        self.assertEqual(pending["state"]["context"], initial["state"]["context"])
        fixed = self.advance(pending["state"], action="ask", question="2010 年 1 月")
        self.assertEqual(fixed["status"], "answer")
        self.assertEqual(fixed["query_context"]["month"], "2010-01")
        self.assertEqual(fixed["query_context"]["country"], "United Kingdom")

    def test_retry_preserves_attempted_scope_without_committing_failed_turn(self):
        first = self.advance(action="ask", question="本月净销售额是多少？")
        missing = DEFAULT_DATABASE.with_name(f"missing-{uuid4().hex}.duckdb")
        failure = handle_chat({
            "action": "ask", "question": "只看英国呢？", "state": first["state"],
        }, database=missing)
        self.assertEqual(failure["status"], "query_error")
        self.assertIsNone(failure["state"]["context"]["country"])
        self.assertEqual(failure["query_context"]["country"], "United Kingdom")
        self.assertEqual(failure["retry"]["query_spec"], failure["query_spec"])
        retry = self.advance(failure["state"], action="retry", plan=failure["retry"])
        self.assertEqual(retry["status"], "answer")
        self.assertEqual(retry["query_spec"], failure["query_spec"])
        self.assertEqual(retry["state"]["context"]["country"], "United Kingdom")

    def test_retry_rejects_changed_spec_before_query(self):
        first = self.advance(action="ask", question="本月净销售额多少？")
        spec = first["query_spec"]
        with patch("chatbi.queryspec.query_month_metric") as query:
            with self.assertRaisesRegex(ValueError, "查询规格"):
                self.advance(first["state"], action="retry", plan={
                    "context": spec["context"], "task": "net_sales",
                    "query_spec": {**spec, "focus": "return_impact"},
                })
            query.assert_not_called()

    def test_ambiguous_metric_requests_definition_and_keeps_pending_scope(self):
        first = self.advance(action="ask", question="本月毛销售额多少？")
        pending = self.advance(first["state"], action="ask", question="英国 GMV 多少？")
        self.assertEqual(pending["status"], "clarify")
        self.assertEqual(pending["state"]["context"], first["state"]["context"])
        self.assertNotIn("query_spec", pending)
        result = self.advance(pending["state"], action="ask", question="销售净额")
        self.assertEqual(result["query_spec"]["metric"], "net_sales")
        self.assertEqual(result["query_spec"]["context"]["country"], "United Kingdom")

    def test_product_name_resolves_to_canonical_sku(self):
        first = self.advance(action="ask", question="本月净销售额多少？")
        result = self.advance(first["state"], action="ask", question="商品名：WHITE HANGING HEART T-LIGHT HOLDER")
        self.assertEqual(result["status"], "answer")
        self.assertEqual(result["query_spec"]["context"]["sku"], "85123A")
        self.assertEqual(result["result"]["value"], "7975.17")

    def test_c02_and_c03_match_distinct_return_signs(self):
        for case_id, kind, focus in (
            ("C02", "comparison", "return_delta"), ("C03", "breakdown", "return_impact"),
        ):
            step = CASES[case_id]["steps"][0]
            with self.subTest(case=case_id):
                reply = self.advance(dashboard=CASES[case_id]["dashboard"], action="ask", question=step["text"])
                self.assertEqual(reply["status"], "answer")
                self.assertEqual(reply["query_spec"]["kind"], kind)
                self.assertEqual(reply["query_spec"]["focus"], focus)
                gold = GOLD[f"{case_id}.1"]
                self.assertEqual(reply["result"]["primary"]["amount"], gold["delta" if case_id == "C02" else focus])

    def test_no_data_confirms_scope_and_existing_session_ignores_dashboard_changes(self):
        dashboard = {"month": "2010-02", "country": "France", "sku": "84964B"}
        first = self.advance(dashboard=dashboard, action="ask", question="本月净销售额是多少？")
        self.assertEqual(first["status"], "no_data")
        self.assertEqual(first["state"]["context"], dashboard)
        self.assertEqual(first["query_spec"]["context"], dashboard)
        second = self.advance(first["state"], CASES["F02"]["dashboard"], action="ask", question="只看英国呢？")
        self.assertEqual(second["status"], "answer")
        self.assertEqual(second["query_context"], {"month": "2010-02", "country": "United Kingdom", "sku": "84964B"})
