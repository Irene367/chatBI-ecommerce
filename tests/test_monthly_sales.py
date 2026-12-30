"""Acceptance checks for the first spec against the independent Retail gold."""

from decimal import Decimal
import json
from pathlib import Path
import unittest
from uuid import uuid4

from chatbi.intents import ask_monthly_sales
from chatbi.monthly import query_monthly_sales
from chatbi.warehouse import DEFAULT_DATABASE


EVALUATION = Path(__file__).resolve().parent.parent / "evaluation"
CASES = {
    case["id"]: case
    for case in json.loads((EVALUATION / "cases.json").read_text(encoding="utf-8"))["cases"]
}
GOLD = json.loads((EVALUATION / "gold.json").read_text(encoding="utf-8"))["results"]


class MonthlySalesAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not DEFAULT_DATABASE.is_file():
            raise RuntimeError("Build the Retail warehouse with python -m chatbi build before running tests.")

    def ask_case(self, case_id):
        case = CASES[case_id]
        step = case["steps"][0]
        dashboard = case["dashboard"]
        result = ask_monthly_sales(
            step["text"], confirmed_month=dashboard["month"], country=dashboard["country"], sku=dashboard["sku"]
        )
        self.assertEqual(result["status"], step["expected"]["status"], result)
        self.assertEqual(result["context"], step["expected"]["context"])
        self.assertEqual(result["currency"], "GBP")
        return result, GOLD[f"{case_id}.1"]

    def test_c01_net_sales_breakdown(self):
        result, gold = self.ask_case("C01")
        self.assertEqual(result["kind"], "breakdown")
        self.assertEqual(result["previous_month"], gold["previous_month"])
        for period in ("previous", "current"):
            self.assertTrue(result[period]["has_records"])
            self.assertEqual({field: result[period][field] for field in gold[period]}, gold[period])
        for field in ("gross_delta", "return_delta", "return_impact", "net_delta"):
            self.assertEqual(result[field], gold[field])
        self.assertEqual(result["primary"]["field"], "net_delta")
        self.assertEqual(result["primary"]["amount"], gold["net_delta"])
        self.assertEqual(Decimal(result["gross_delta"]) + Decimal(result["return_impact"]), Decimal(result["net_delta"]))

    def test_c02_return_delta_is_positive(self):
        result, gold = self.ask_case("C02")
        self.assertEqual(result["kind"], "comparison")
        self.assertEqual(result["metric"], gold["metric"])
        self.assertEqual(result["previous"]["return_deduction"], gold["previous"])
        self.assertEqual(result["current"]["return_deduction"], gold["current"])
        self.assertEqual(result["return_delta"], gold["delta"])
        self.assertEqual(result["primary"]["field"], "return_delta")
        self.assertEqual(result["primary"]["amount"], gold["delta"])
        self.assertIn("增加", result["primary"]["summary"])

    def test_c03_return_impact_is_negative(self):
        result, gold = self.ask_case("C03")
        self.assertEqual(result["kind"], "breakdown")
        self.assertEqual(result["return_impact"], gold["return_impact"])
        self.assertEqual(result["primary"]["field"], "return_impact")
        self.assertEqual(result["primary"]["amount"], gold["return_impact"])
        self.assertIn("−£", result["primary"]["summary"])

    def test_filters_apply_to_both_periods_and_keep_an_empty_side(self):
        result = query_monthly_sales(month="2010-02", country="United Kingdom", sku="21780")
        self.assertEqual(result["status"], "answer")
        self.assertEqual(result["previous"]["net_sales"], "1079.92")
        self.assertEqual(result["current"]["net_sales"], "0.00")
        self.assertEqual(result["net_delta"], "-1079.92")
        self.assertTrue(result["previous"]["has_records"])
        self.assertFalse(result["current"]["has_records"])

        new_item = query_monthly_sales(month="2010-02", country="United Kingdom", sku="84964B")
        self.assertEqual(new_item["status"], "answer")
        self.assertEqual(new_item["net_delta"], "960.00")
        self.assertFalse(new_item["previous"]["has_records"])
        self.assertTrue(new_item["current"]["has_records"])

    def test_no_records_and_zero_returns_are_distinct(self):
        absent = query_monthly_sales(month="2010-02", country="France", sku="84964B")
        self.assertEqual(absent["status"], "no_data")
        self.assertNotIn("primary", absent)

        zero = query_monthly_sales(month="2010-02", country="France", sku="22326")
        self.assertEqual(zero["status"], "answer")
        self.assertTrue(zero["current"]["has_records"])
        self.assertEqual(zero["current"]["return_deduction"], "0.00")

    def test_return_improvement_corrects_a_negative_premise(self):
        result = ask_monthly_sales(
            "其中退货变化拖累了多少？", confirmed_month="2010-02", sku="85123A"
        )
        self.assertEqual(result["status"], "answer")
        self.assertEqual(result["primary"]["amount"], GOLD["F02.3"]["return_impact"])
        self.assertIn("抵消了部分下滑", result["primary"]["summary"])

    def test_explicit_month_and_year_boundary(self):
        result = ask_monthly_sales("2010 年 1 月退货比 12 月变化多少？", confirmed_month="2010-02")
        self.assertEqual(result["status"], "answer")
        self.assertEqual(result["context"]["month"], "2010-01")
        self.assertEqual(result["previous_month"], "2009-12")

    def test_baseline_only_keeps_the_confirmed_current_month(self):
        result = ask_monthly_sales("相比 1 月，退货变化对净销售额有多少影响？", confirmed_month="2010-02")
        self.assertEqual(result["status"], "answer")
        self.assertEqual(result["context"]["month"], "2010-02")
        self.assertEqual(result["primary"]["amount"], GOLD["C03.1"]["return_impact"])


    def test_invalid_scope_and_unsupported_questions(self):
        self.assertEqual(query_monthly_sales(month="2011-12")["status"], "out_of_range")
        self.assertEqual(query_monthly_sales(month="2010-13")["status"], "clarify")
        self.assertEqual(query_monthly_sales(month="2010-02", sku="UNKNOWN-SKU")["status"], "clarify")
        non_adjacent = ask_monthly_sales("3 月净销售额比 1 月少了多少？", confirmed_month="2010-02")
        self.assertEqual(non_adjacent["status"], "clarify")
        unsupported = ask_monthly_sales("这笔退货退款到账了吗？", confirmed_month="2010-02")
        self.assertEqual(unsupported["status"], "unsupported")

    def test_read_only_query_error_keeps_scope(self):
        missing = DEFAULT_DATABASE.with_name(f"missing-{uuid4().hex}.duckdb")
        result = query_monthly_sales(month="2010-02", country="France", database=missing)
        self.assertEqual(result["status"], "query_error")
        self.assertEqual(result["context"], {"month": "2010-02", "country": "France", "sku": None})
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
