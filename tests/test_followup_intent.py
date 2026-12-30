"""Regression checks for evidence, task transitions and implicit calendar periods."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from chatbi.conversation import handle_chat
from test_model_intent import proposal, set_value


class FollowupEvidenceTests(TestCase):
    def ask(self, question, output, *, state=None, dashboard=None):
        dashboard = dashboard or {"month": "2010-02", "country": None, "sku": None}
        return handle_chat(
            {"action": "ask", "question": question, "state": state, "dashboard": dashboard},
            intent_model=Mock(return_value=output),
        )

    def test_f08_corrects_task_and_uses_implied_period_then_keeps_task(self):
        first = self.ask("这次下滑主要来自哪里？", proposal("ranking"))
        self.assertEqual(first["query_spec"]["kind"], "breakdown")
        self.assertEqual(first["result"]["primary"]["amount"], "-79214.80")
        self.assertEqual(first["alignment"]["candidate_task"], "ranking")
        self.assertEqual(first["alignment"]["task_confirmed"], "net_delta")
        rank = self.ask("哪些商品拖累最大？", proposal(), state=first["state"])
        self.assertEqual(rank["query_spec"]["kind"], "ranking")
        selected = handle_chat({"action": "select_sku", "sku": "85123A", "state": rank["state"]})
        change = self.ask("其中退货冲减多了多少？", proposal("return_delta", comparison="2010-01"),
                          state=selected["state"])
        self.assertEqual(change["intent"]["comparison_mention"], None)
        self.assertEqual(change["alignment"]["period_source"], "default_previous_month")
        self.assertTrue(change["alignment"]["implicit_period_echo"])
        self.assertEqual(change["query_spec"]["previous_month"], "2010-01")
        self.assertEqual(change["result"]["primary"]["amount"], "-7.50")
        frozen = deepcopy(change)
        uk = self.ask("只看英国呢？", proposal("ranking", country=set_value("英国")), state=change["state"])
        self.assertEqual(uk["alignment"]["task_source"], "scope_only")
        self.assertEqual(uk["query_spec"]["focus"], "return_delta")
        self.assertEqual(uk["query_spec"]["context"], {"month": "2010-02", "country": "United Kingdom", "sku": "85123A"})
        self.assertEqual(uk["result"]["primary"]["amount"], "-25.20")
        self.assertEqual(change, frozen)

    def test_a_scope_only_question_with_no_success_needs_a_task(self):
        with patch("chatbi.conversation.execute_task") as execute:
            result = self.ask("只看法国呢？", proposal("ranking", country=set_value("法国")))
            self.assertEqual(result["status"], "clarify")
            self.assertIn("task", result["state"]["pending"]["fields"])
            self.assertEqual(result["state"]["context"]["country"], None)
            execute.assert_not_called()

    def test_explicit_non_adjacent_baseline_has_priority_over_model_echo(self):
        with patch("chatbi.conversation.execute_task") as execute:
            result = self.ask("对比 2010 年 3 月，本月退货多了多少？",
                              proposal("return_delta", comparison="2010-01"))
            self.assertEqual(result["status"], "clarify")
            self.assertIn("2010-01", result["message"] if "message" in result else result["result"]["message"])
            self.assertEqual(result["state"]["context"]["month"], "2010-02")
            execute.assert_not_called()

    def test_unverified_baseline_cannot_become_the_default(self):
        with patch("chatbi.conversation.execute_task") as execute:
            result = self.ask("本月退货比之前多了多少？", proposal("return_delta", comparison="2010-05"))
            self.assertEqual(result["status"], "intent_error")
            self.assertEqual(result["intent_error_code"], "ungrounded_period")
            execute.assert_not_called()

    def test_previous_month_crosses_calendar_year(self):
        result = self.ask("本月退货冲减多了多少？", proposal("return_delta", comparison="2009-12"),
                          dashboard={"month": "2010-01", "country": None, "sku": None})
        self.assertEqual(result["status"], "answer")
        self.assertEqual(result["query_spec"]["previous_month"], "2009-12")
        self.assertEqual(result["alignment"]["period_source"], "default_previous_month")

    def test_ambiguous_cause_or_rank_asks_for_choice(self):
        with patch("chatbi.conversation.execute_task") as execute:
            result = self.ask("看一下主要拖累。", proposal("ranking"))
            self.assertEqual(result["status"], "clarify")
            self.assertIsNone(result["state"]["task"])
            self.assertIn("商品拖累排行", result["message"])
            execute.assert_not_called()
