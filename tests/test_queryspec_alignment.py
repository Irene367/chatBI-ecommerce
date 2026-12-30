"""Spec 10 coverage using unchanged G-series gold and controlled model candidates."""

from copy import deepcopy
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from chatbi.conversation import handle_chat
from test_model_intent import proposal, set_value


EVALUATION = Path(__file__).resolve().parents[1] / "evaluation"
CASES = {case["id"]: case for case in json.loads(
    (EVALUATION / "generalization-cases.json").read_text(encoding="utf-8")
)["cases"]}
GOLD = json.loads((EVALUATION / "generalization-gold.json").read_text(encoding="utf-8"))["results"]


class QuerySpecAlignmentTests(TestCase):
    def ask(self, question, model_result, *, dashboard, state=None):
        return handle_chat(
            {"action": "ask", "question": question, "dashboard": dashboard, "state": state},
            intent_model=Mock(return_value=model_result),
        )

    def assert_query(self, case, index, result):
        step = case["steps"][index]
        wanted = step["expected"]
        spec = {"version": 1, "currency": "GBP", "context": wanted["context"], **wanted["query_spec"]}
        self.assertEqual(result["status"], wanted["status"])
        self.assertEqual(result["query_spec"], spec)
        self.assertEqual(result["state"], wanted["after"])
        gold = GOLD[f"{case['id']}.{index + 1}"]
        if spec["kind"] == "ranking":
            self.assertEqual([{key: row[key] for key in ("key", "previous", "current", "delta")}
                              for row in result["result"]["rows"]], gold["rows"])
        else:
            for field in ("gross_delta", "return_delta", "return_impact", "net_delta"):
                self.assertEqual(result["result"][field], gold[field])
            for period in ("previous", "current"):
                self.assertEqual({key: result["result"][period][key] for key in gold[period]}, gold[period])

    def test_g02_corrects_swapped_roles_and_weak_task_without_losing_country(self):
        case = CASES["G02"]
        dashboard = case["dashboard"]
        steps = case["steps"]
        current, baseline = "2010 年 11 月", "2010 年 10 月"
        for task, query_text, baseline_text in (
            ("net_delta", current, baseline), ("net_sales", current, baseline), ("net_delta", baseline, current),
        ):
            with self.subTest(task=task, month=query_text):
                first = self.ask(steps[0]["text"], proposal(task, month=set_value(query_text), comparison=baseline_text),
                                 dashboard=dashboard)
                self.assert_query(case, 0, first)
                self.assertEqual(first["alignment"]["candidate_task"], task)
                self.assertEqual(first["alignment"]["periods"]["candidate"]["current"], query_text)
                second = self.ask(steps[1]["text"], proposal("net_sales", country=set_value("法国")),
                                  dashboard=dashboard, state=first["state"])
                self.assert_query(case, 1, second)
                third = self.ask(steps[2]["text"], proposal("ranking"), dashboard=dashboard, state=second["state"])
                self.assert_query(case, 2, third)
                self.assertEqual(first["query_spec"]["context"]["country"], "United Kingdom")

    def test_g06_old_ranking_selects_sku_but_keeps_latest_breakdown(self):
        case = CASES["G06"]
        steps = case["steps"]
        dashboard = case["dashboard"]
        rank = self.ask(steps[0]["text"], proposal("ranking"), dashboard=dashboard)
        self.assert_query(case, 0, rank)
        breakdown = self.ask(steps[1]["text"], proposal("net_delta"), dashboard=dashboard, state=rank["state"])
        self.assert_query(case, 1, breakdown)
        frozen = deepcopy(breakdown)
        with patch("chatbi.conversation.execute_task") as query:
            chosen = handle_chat({"action": "select_sku", "sku": steps[2]["sku"], "state": breakdown["state"]})
            self.assertEqual(chosen["status"], "selection_applied")
            self.assertEqual(chosen["state"], steps[2]["expected"]["after"])
            query.assert_not_called()
        for candidate in (None, "net_sales", "ranking"):
            with self.subTest(candidate=candidate):
                answer = self.ask(steps[3]["text"], proposal(candidate), dashboard=dashboard, state=chosen["state"])
                self.assert_query(case, 3, answer)
                self.assertEqual(answer["alignment"]["task_source"], "task_reference")
        self.assertEqual(frozen, breakdown)

    def test_ambiguous_roles_and_bad_candidate_cannot_submit_sql(self):
        case = CASES["G02"]
        with patch("chatbi.conversation.execute_task") as query:
            ambiguous = self.ask("2010 年 10 月和 2010 年 11 月，净额差多少？",
                                 proposal("net_delta", month=set_value("2010 年 10 月"), comparison="2010 年 11 月"),
                                 dashboard=case["dashboard"])
            self.assertEqual(ambiguous["status"], "clarify")
            self.assertEqual(ambiguous["state"]["context"], case["dashboard"])
            invalid = self.ask(case["steps"][0]["text"], {**proposal("net_delta"), "sql": "SELECT 1"},
                               dashboard=case["dashboard"])
            self.assertEqual(invalid["status"], "intent_error")
            self.assertEqual(invalid["state"], {"context": case["dashboard"], "task": None, "pending": None})
            query.assert_not_called()

    def test_conflicting_base_clarifies_then_accepts_base_only_correction(self):
        case = CASES["G07"]
        dashboard = case["dashboard"]
        started = case["steps"][0]["expected"]["after"]
        with patch("chatbi.conversation.execute_task") as query:
            issue = self.ask(case["steps"][1]["text"],
                             proposal("return_delta", month=set_value("2010 年 9 月"),
                                      country={"op": "clear", "mention": "市场换德国"}, comparison="2010 年 6 月"),
                             dashboard=dashboard, state=started)
            self.assertEqual(issue["status"], "clarify")
            self.assertIn("2010-08", issue["message"])
            self.assertEqual(issue["alignment"]["country_override"]["to"], set_value("德国"))
            self.assertEqual(issue["state"], case["steps"][1]["expected"]["after"])
            query.assert_not_called()
        confirm = self.ask("改和 2010 年 8 月比。", proposal("net_sales", month=set_value("2010 年 8 月")),
                           dashboard=dashboard, state=issue["state"])
        self.assertEqual(confirm["query_spec"]["previous_month"], "2010-08")
        self.assertEqual(confirm["state"], case["steps"][2]["expected"]["after"])
        self.assertEqual(confirm["result"]["primary"]["amount"], GOLD["G07.3"]["delta"])

    def test_explicit_new_task_beats_a_reference(self):
        case = CASES["G06"]
        state = case["steps"][2]["expected"]["after"]
        answer = self.ask("还是刚才拆净额的口径，另外改看本月毛销售额。", proposal("ranking"),
                          dashboard=case["dashboard"], state=state)
        self.assertEqual(answer["query_spec"]["kind"], "metric")
        self.assertEqual(answer["query_spec"]["metric"], "gross_sales")
        self.assertEqual(answer["query_spec"]["context"], state["context"])
