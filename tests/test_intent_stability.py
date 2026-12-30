"""Fault injection for the model wire contract and bounded recovery."""

from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from io import BytesIO

from chatbi.conversation import DEFAULT_CONTEXT, handle_chat
from chatbi.intent_structure import MAX_RESPONSE_BYTES, ModelOutput, IntentError
from chatbi.model_intent import ChatIntentModel, resolve_candidate
from chatbi.queryspec import execute_task
from test_model_intent import proposal, set_value


class IntentStabilityTests(TestCase):
    scope = {"month": "2010-02", "country": "United Kingdom", "sku": "85123A"}
    initial = {"context": scope, "task": "net_sales", "pending": None}
    question = "这款本月净销售额多少？"

    def ask(self, model, question=None, state=None):
        live = deepcopy(state if state is not None else self.initial)
        reply = handle_chat({"action": "ask", "question": question or self.question, "state": live},
                            intent_model=model)
        self.assertEqual(live, state if state is not None else self.initial)
        return reply

    def run_blocked(self, source, code, path):
        model = Mock(return_value=source)
        with patch("chatbi.conversation.execute_task") as query:
            result = self.ask(model)
            self.assertEqual(result["status"], "intent_error")
            self.assertEqual(result["intent_diagnostic"]["code"], code)
            self.assertEqual(result["intent_diagnostic"]["path"], path)
            self.assertFalse(result["retryable"])
            self.assertEqual(result["state"], self.initial)
            self.assertNotIn("query_spec", result)
            query.assert_not_called()
        model.assert_called_once()

    def test_only_wrappers_and_proven_neutral_fields_can_be_repaired(self):
        answer = proposal("net_sales")
        del answer["issue"]
        del answer["comparison_mention"]
        provider = Mock(return_value=ModelOutput("\ufeff\n" + "\x60"*3 + "json\n" + json.dumps(answer) + "\n" + "\x60"*3))
        with patch("chatbi.conversation.execute_task", wraps=execute_task) as query:
            result = self.ask(provider)
        self.assertEqual(result["status"], "answer")
        self.assertEqual(result["result"]["value"], "7280.07")
        self.assertEqual(result["query_spec"]["context"], self.scope)
        self.assertEqual(result["intent_recovery"]["recovery"], "normalized")
        self.assertEqual(result["intent_recovery"]["attempts"][0]["repairs"], [
            "strip_bom", "unwrap_json_fence", "fill_issue_null", "fill_comparison_null",
        ])
        provider.assert_called_once()
        query.assert_called_once()

    def test_invalid_json_truncation_and_missing_scope_repeat_full_generation(self):
        missing = proposal("net_sales")
        del missing["filters"]["country"]
        for bad, expected in [
            (ModelOutput('{"task":'), "invalid_json"),
            (ModelOutput('{"task":', "length"), "incomplete"),
            (missing, "missing_key"),
        ]:
            with self.subTest(code=expected), patch("chatbi.conversation.execute_task", wraps=execute_task) as query:
                provider = Mock(side_effect=[bad, proposal("net_sales")])
                result = self.ask(provider)
                self.assertEqual(result["status"], "answer")
                self.assertEqual(result["intent_recovery"]["recovery"], "retried")
                first, second = result["intent_recovery"]["attempts"]
                self.assertEqual(first["error"]["code"], expected)
                self.assertTrue(second["shape_valid"])
                self.assertEqual(provider.call_count, 2)
                self.assertEqual(provider.call_args_list[0].args, provider.call_args_list[1].args)
                self.assertEqual(provider.call_args.args[1]["context"], self.scope)
                query.assert_called_once()

    def test_two_bad_candidates_keep_pending_and_confirmed_values(self):
        held = {**self.initial, "pending": {"context": self.scope, "task": None, "fields": ["task"]}}
        candidate = proposal("net_sales", country={"op": "set", "mention": None})
        provider = Mock(side_effect=[candidate, candidate])
        with patch("chatbi.conversation.execute_task") as query:
            reply = self.ask(provider, state=held)
            self.assertEqual(reply["status"], "intent_error")
            self.assertEqual(reply["intent_diagnostic"]["path"], "/filters/country/mention")
            self.assertEqual(reply["state"], held)
            self.assertNotIn("query_spec", reply)
            self.assertEqual(len(reply["intent_recovery"]["attempts"]), 2)
            query.assert_not_called()
        self.assertEqual(provider.call_count, 2)

    def test_executable_blocks_and_missing_business_evidence_stop_before_sql(self):
        valid = json.dumps(proposal("net_sales"))
        observations = [
            (ModelOutput(valid.replace('"op": "set"', '"op": "inherit", "op": "set"', 1)),
             "duplicate_key", "/task/op"),
            (ModelOutput(valid + valid), "mixed_output", "/"),
            (ModelOutput("Here is the answer: " + valid), "mixed_output", "/"),
            (ModelOutput(" " * (MAX_RESPONSE_BYTES + 1)), "response_too_large", "/"),
            ({**proposal("net_sales"), "sql": "SELECT 1"}, "unexpected_key", "/sql"),
            (proposal("unknown"), "invalid_enum", "/task/id"),
            (proposal("net_sales", sku=set_value("20748")), "ungrounded_sku", "/filters/sku/mention"),
            (proposal("net_sales", month={"op": "inherit", "mention": "本月"}),
             "unexpected_key", "/filters/month/mention"),
        ]
        for candidate, code, path in observations:
            with self.subTest(code=code, path=path):
                self.run_blocked(candidate, code, path)

    def test_confirmed_ambiguity_does_not_use_format_retry(self):
        provider = Mock(return_value=proposal(
            decision="clarify", issue={"reason": "ambiguous_metric", "field": "task"},
        ))
        with patch("chatbi.conversation.execute_task") as query:
            result = self.ask(provider, question="看一下主要拖累。")
            self.assertEqual(result["status"], "clarify")
            self.assertEqual(result["state"]["context"], self.scope)
            query.assert_not_called()
        provider.assert_called_once()

    def test_no_retry_after_total_deadline(self):
        provider = Mock(side_effect=IntentError("transport", retryable=True))
        with patch("chatbi.model_intent.perf_counter", side_effect=[0, 151, 151]):
            resolution = resolve_candidate(provider, self.question, self.initial, self.scope, "net_sales",
                                           "net_sales", started=0)
        self.assertIsNone(resolution.intent)
        self.assertEqual(str(resolution.error), "transport")
        provider.assert_called_once()

    def test_http_mode_envelope_retry_and_refusal_policy(self):
        client = ChatIntentModel("http://127.0.0.1:9/v1/chat/completions", "local-test", 3, {},
                                 output_mode="schema")
        valid = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(proposal("net_sales"))}}]}
        incomplete = {"choices": [{"finish_reason": "length", "message": {"content": "{"}}]}
        requests = []

        def response(request, *, timeout):
            requests.append((json.loads(request.data), timeout))
            data = incomplete if len(requests) == 1 else valid
            return BytesIO(json.dumps(data).encode())

        opener = Mock(open=Mock(side_effect=response))
        with patch("chatbi.model_intent.build_opener", return_value=opener), patch(
            "chatbi.conversation.execute_task", wraps=execute_task
        ) as query:
            result = self.ask(client)
            self.assertEqual(result["status"], "answer")
            self.assertEqual(result["intent_recovery"]["recovery"], "retried")
            self.assertEqual(requests[0][0]["response_format"]["type"], "json_schema")
            self.assertEqual(requests[0][0]["messages"][1], requests[1][0]["messages"][1])
            self.assertIn("incomplete", requests[1][0]["messages"][0]["content"])
            self.assertGreater(requests[1][0]["max_tokens"], requests[0][0]["max_tokens"])
            self.assertLessEqual(requests[1][1], requests[0][1])
            query.assert_called_once()

        for injected, expected in [
            (HTTPError(client.url, 401, "Access denied", {}, BytesIO()), "http_401"),
            (BytesIO(b'{"choices":[{"finish_reason":"content_filter","message":{"content":null}}]}'), "provider_refusal"),
            (BytesIO(b'{"choices":[{"finish_reason":"tool_calls","message":{"tool_calls":[{}]}}]}'), "unexpected_tool_call"),
        ]:
            with self.subTest(expected=expected), patch("chatbi.conversation.execute_task") as query:
                opener = Mock(open=Mock(side_effect=[injected]))
                with patch("chatbi.model_intent.build_opener", return_value=opener):
                    denied = self.ask(client)
                self.assertEqual(denied["intent_error_code"], expected)
                self.assertEqual(denied["state"], self.initial)
                opener.open.assert_called_once()
                query.assert_not_called()

    def test_retryable_service_failure_still_executes_only_after_validation(self):
        provider = Mock(side_effect=[IntentError("transport", retryable=True), proposal("net_sales")])
        with patch("chatbi.conversation.execute_task", wraps=execute_task) as query:
            reply = self.ask(provider)
            self.assertEqual(reply["intent_recovery"]["recovery"], "retried")
            self.assertEqual(reply["result"]["value"], "7280.07")
            query.assert_called_once()
        self.assertEqual(provider.call_count, 2)
