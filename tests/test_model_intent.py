"""Verify the model contract independently from a particular provider."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from chatbi.conversation import DEFAULT_CONTEXT, handle_chat
from chatbi.model_intent import IntentError


def proposal(task=None, *, month=None, country=None, sku=None, comparison=None, issue=None, decision="interpret"):
    operations = {key: value or {"op": "inherit"} for key, value in (("month", month), ("country", country), ("sku", sku))}
    return {
        "decision": decision, "task": {"op": "set", "id": task} if task else {"op": "inherit"},
        "filters": operations, "comparison_mention": comparison, "issue": issue,
    }


def set_value(mention):
    return {"op": "set", "mention": mention}


class ModelIntentAcceptance(TestCase):
    def ask(self, question, model, *, state=None, dashboard=None):
        return handle_chat({
            "action": "ask", "question": question, "state": state, "dashboard": dashboard or DEFAULT_CONTEXT,
        }, intent_model=model)

    def test_lexical_intent_and_country_only_followup_execute_fixed_query(self):
        scenario = {"month": "2010-02", "country": None, "sku": "85123A"}
        model = Mock(return_value=proposal("return_impact"))
        first = self.ask("退货对本月的影响多少？", model, dashboard=scenario)
        frozen = deepcopy(first["query_spec"])
        second = self.ask("只看英国呢？", model, state=first["state"])
        self.assertEqual(first["query_spec"], frozen)
        self.assertEqual(first["result"]["primary"]["amount"], "7.50")
        self.assertEqual(second["result"]["primary"]["amount"], "25.20")
        self.assertEqual(second["query_spec"], {
            **frozen, "context": {**scenario, "country": "United Kingdom"},
        })
        self.assertEqual(second["intent_source"], "model")
        self.assertEqual(second["alignment"]["task_source"], "scope_only")
        self.assertEqual(second["state"]["task"], "return_impact")
        model.assert_called_once()

    def test_model_cannot_invent_filter_or_inject_query(self):
        fake = proposal("net_sales", country=set_value("英国"))
        extra = {**proposal("net_sales"), "sql": "SELECT 1"}
        with patch("chatbi.conversation.execute_task") as execute:
            for response in (fake, extra):
                result = self.ask("本月净销售额多少？", Mock(return_value=response))
                self.assertEqual(result["status"], "intent_error")
                self.assertEqual(result["state"]["context"], DEFAULT_CONTEXT)
                self.assertNotIn("query_spec", result)
            execute.assert_not_called()

    def test_model_failure_keeps_state_and_retry_uses_original_question(self):
        model = Mock(side_effect=[IntentError("transport"), proposal("net_sales")])
        with patch("chatbi.conversation.execute_task") as aggregate:
            reply = self.ask("本月净销售额多少？", model)
            self.assertEqual(reply["status"], "intent_error")
            self.assertEqual(reply["intent_error_code"], "transport")
            aggregate.assert_not_called()
        retry = self.ask("本月净销售额多少？", model)
        self.assertEqual(retry["status"], "answer")
        self.assertEqual(retry["result"]["value"], "527144.16")

    def test_real_same_name_candidates_are_clarified_then_resume(self):
        name = "BATHROOM METAL SIGN"
        model = Mock(side_effect=[proposal("net_sales", sku=set_value(name)), proposal()])
        with patch("chatbi.conversation.execute_task") as aggregate:
            pending = self.ask(name + " 本月净销售额多少？", model)
            self.assertEqual(pending["status"], "clarify")
            self.assertEqual([option["sku"] for option in pending["sku_options"]], ["21171", "82580"])
            self.assertEqual(pending["state"]["context"], DEFAULT_CONTEXT)
            aggregate.assert_not_called()
        selected = handle_chat({"action": "select_sku", "sku": "21171", "state": pending["state"]}, intent_model=model)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(selected["status"], "selection_applied")
        answer = self.ask("继续", model, state=selected["state"])
        self.assertEqual(answer["query_spec"]["context"]["sku"], "21171")
        self.assertEqual(answer["query_spec"]["metric"], "net_sales")

    def test_month_bounds_and_conflicting_comparison_never_take_numbers(self):
        with patch("chatbi.conversation.execute_task") as aggregate:
            result = self.ask("2011 年 12 月净额比 11 月少多少？", Mock(return_value=proposal(
                "net_delta", month=set_value("2011 年 12 月"), comparison="11 月",
            )))
            self.assertEqual(result["status"], "out_of_range")
            self.assertIn("12 月 9 日", result["message"])
            result = self.ask("3 月净销售额比 1 月少多少？", Mock(return_value=proposal(
                "net_delta", month=set_value("3 月"), comparison="1 月",
            )))
            self.assertEqual(result["status"], "clarify")
            self.assertEqual(result["state"]["context"], DEFAULT_CONTEXT)
            aggregate.assert_not_called()

    def test_model_reformatted_month_binds_to_question_and_confirmed_year(self):
        model = Mock(return_value=proposal(
            "return_delta", month=set_value("2010-02"), comparison="2010 年 1 月",
        ))
        quote = "2 月退货比 1 月多了多少？"
        result = self.ask(quote, model)
        self.assertEqual(result["status"], "answer")
        self.assertEqual(result["intent"]["filters"]["month"]["mention"], "2 月")
        self.assertEqual(result["intent"]["comparison_mention"], "1 月")
        self.assertEqual(result["query_spec"]["previous_month"], "2010-01")
        self.assertEqual(result["result"]["primary"]["amount"], "5118.76")
        with patch("chatbi.conversation.execute_task") as aggregate:
            invented = self.ask("本月退货金额多少？", Mock(return_value=proposal(
                "return_deduction", month=set_value("2010-07"),
            )))
            self.assertEqual(invented["status"], "intent_error")
            aggregate.assert_not_called()

    def test_selected_product_reference_can_only_reuse_the_active_sku(self):
        scenario = {**DEFAULT_CONTEXT, "sku": "85123A"}
        question = "这款本月净销售额多少？"
        with patch("chatbi.conversation.execute_task") as aggregate:
            changed = self.ask(question, Mock(return_value=proposal("net_sales", sku=set_value("20748"))), dashboard=scenario)
            self.assertEqual(changed["status"], "intent_error")
            aggregate.assert_not_called()
        echo = self.ask(question, Mock(return_value=proposal("net_sales", sku=set_value("85123A"))), dashboard=scenario)
        self.assertEqual(echo["intent"]["filters"]["sku"], {"op": "inherit"})
        self.assertEqual(echo["query_spec"]["context"], scenario)
        self.assertEqual(echo["result"]["value"], "7975.17")

    def test_known_boundaries_and_missing_referent_are_decided_before_provider(self):
        model = Mock(side_effect=IntentError("transport"))
        unsupported = self.ask("最近一笔退货对应原订单是哪笔？退款到账了吗？", model)
        self.assertEqual(unsupported["status"], "unsupported")
        pending = self.ask("这款的退货冲减额是多少？", model)
        self.assertEqual(pending["status"], "clarify")
        self.assertEqual(pending["state"]["pending"]["fields"], ["sku"])
        self.assertEqual(pending["state"]["pending"]["task"], "return_deduction")
        model.assert_not_called()

    def test_fixed_query_failure_retries_without_calling_model_again(self):
        model = Mock(return_value=proposal("net_sales"))
        failure = {
            "status": "query_error", "context": DEFAULT_CONTEXT,
            "query_spec": {
                "version": 1, "kind": "metric", "metric": "net_sales", "focus": "net_sales",
                "context": DEFAULT_CONTEXT, "previous_month": None, "by": None, "currency": "GBP",
            },
        }
        with patch("chatbi.conversation.execute_task", return_value=deepcopy(failure)):
            failed = self.ask("本月净销售额多少？", model)
        retry = handle_chat({
            "action": "retry", "state": failed["state"], "plan": failed["retry"],
        }, intent_model=model)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(retry["query_spec"], failure["query_spec"])
        self.assertEqual(retry["result"]["value"], "527144.16")
