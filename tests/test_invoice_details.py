"""F07/F08 acceptance for immutable answer scopes and return invoice totals."""

import json
from pathlib import Path
from unittest import TestCase

from chatbi.conversation import handle_chat
from chatbi.details import PAGE_SIZE, query_invoice_details
from chatbi.monthly import query_month_metric
from chatbi.warehouse import DEFAULT_DATABASE


EVAL = Path(__file__).resolve().parents[1] / "evaluation"
CASES = {case["id"]: case for case in json.loads((EVAL / "cases.json").read_text(encoding="utf-8"))["cases"]}
GOLD = json.loads((EVAL / "gold.json").read_text(encoding="utf-8"))["results"]


def snapshot(response, step_number):
    result = response["result"]
    if result["kind"] == "metric":
        totals = {"current": result["value"]}
    else:
        totals = {"current": result["current"]["return_deduction"], "previous": result["previous"]["return_deduction"]}
    return {
        "answer_id": f"answer-{step_number}", "context": response["query_context"],
        "previous_month": result.get("previous_month"), "currency": result["currency"], "totals": totals,
    }


class InvoiceDetailAcceptance(TestCase):
    @classmethod
    def setUpClass(cls):
        if not DEFAULT_DATABASE.is_file():
            raise RuntimeError("Build the Retail warehouse with python -m chatbi build before running tests.")

    def run_conversation_case(self, case_id):
        case = CASES[case_id]
        state = None
        answers = {}
        for number, step in enumerate(case["steps"], 1):
            with self.subTest(case=case_id, step=number):
                action = step["action"]
                expected = step["expected"]
                gold = GOLD.get(f"{case_id}.{number}")
                if action == "open_dashboard":
                    continue
                if action == "open_detail":
                    frozen = snapshot(answers[step["source_step"]], step["source_step"])
                    result = query_invoice_details({"source": frozen, "period": step["period"]})
                    self.assertEqual(result["source_id"], frozen["answer_id"])
                    self.assertEqual(result["period"], step["period"])
                    self.assertTrue(result["reconciled"])
                    for key in ("month", "line_type", "row_count", "signed_total", "display_total"):
                        self.assertEqual(result[key], gold[key])
                    audits = [{key: row[key] for key in sample} for row, sample in zip(result["rows"], gold["audit_sample"])]
                    self.assertEqual(audits, gold["audit_sample"])
                else:
                    event = {"question": step["text"]} if action == "ask" else {"sku": step["sku"]}
                    result = handle_chat({"action": action, "dashboard": case["dashboard"], "state": state, **event})
                    state = result["state"]
                    if action == "ask":
                        answers[number] = result
                        data = result["result"]
                        self.assertEqual(data["kind"], expected["reference"]["kind"])
                        if data["kind"] == "metric":
                            self.assertEqual(data["value"], gold["value"])
                        if data["kind"] == "comparison":
                            self.assertEqual(data["return_delta"], gold["delta"])
                self.assertEqual(result["status"], expected["status"])
                self.assertEqual(result["context"], expected["context"])
        return state, answers

    def test_f07_older_answer_keeps_both_periods_and_country(self):
        state, answers = self.run_conversation_case("F07")
        self.assertEqual(state["context"], {"month": "2010-03", "country": None, "sku": "85123A"})
        self.assertEqual(answers[2]["result"]["value"], "100.60")
        self.assertEqual(answers[1]["query_context"]["country"], "United Kingdom")

    def test_f08_dashboard_to_uk_return_details(self):
        state, answers = self.run_conversation_case("F08")
        self.assertEqual(state["context"]["country"], "United Kingdom")
        self.assertEqual(answers[5]["result"]["current"]["return_deduction"], "55.40")
        self.assertEqual(answers[6]["result"]["current"]["return_deduction"], "37.70")

    def test_paging_uses_the_full_total_even_when_rows_change(self):
        scope = {"month": "2010-02", "country": None, "sku": None}
        value = query_month_metric(**scope, metric="return_deduction")["value"]
        source = {"answer_id": "all-returns", "context": scope, "totals": {"current": value}, "currency": "GBP"}
        first = query_invoice_details({"source": source, "period": "current"})
        second = query_invoice_details({"source": source, "period": "current", "page": 2})
        self.assertGreater(first["row_count"], PAGE_SIZE)
        self.assertEqual(len(first["rows"]), PAGE_SIZE)
        self.assertNotEqual(first["rows"], second["rows"])
        for key in ("row_count", "signed_total", "display_total", "expected_total"):
            self.assertEqual(first[key], second[key])
        self.assertTrue(second["reconciled"])

    def test_zero_returns_and_snapshot_mismatch(self):
        scope = {"month": "2010-02", "country": "France", "sku": "22326"}
        source = {"answer_id": "zero", "context": scope, "totals": {"current": "0.00"}, "currency": "GBP"}
        result = query_invoice_details({"source": source, "period": "current"})
        self.assertEqual((result["rows"], result["row_count"], result["display_total"]), ([], 0, "0.00"))
        self.assertTrue(result["reconciled"])
        different = query_invoice_details({"source": {**source, "totals": {"current": "1.23"}}, "period": "current"})
        self.assertFalse(different["reconciled"])
        self.assertEqual((different["expected_total"], different["display_total"]), ("1.23", "0.00"))
        with self.assertRaises(ValueError):
            query_invoice_details({"source": source, "period": "previous"})
