"""C04 and product ranking edge cases for both the Retail and staged data."""

from contextlib import closing
from datetime import date
import json
from pathlib import Path
import unittest

import duckdb

from chatbi.intents import ask_monthly_sales
from chatbi.ranking import PRODUCT_RANKING, query_product_ranking
from chatbi.warehouse import DEFAULT_DATABASE


EVALUATION = Path(__file__).resolve().parents[1] / "evaluation"
C04_FIELDS = ("key", "previous", "current", "delta")


class ProductRankingAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not DEFAULT_DATABASE.is_file():
            raise RuntimeError("Build the Retail warehouse with python -m chatbi build before running tests.")

    def test_c04_question_matches_gold_in_order(self):
        cases = json.loads((EVALUATION / "cases.json").read_text(encoding="utf-8"))["cases"]
        case = next(case for case in cases if case["id"] == "C04")
        scope = case["dashboard"]
        step = case["steps"][0]
        result = ask_monthly_sales(
            step["text"], confirmed_month=scope["month"], country=scope["country"], sku=scope["sku"]
        )
        gold = json.loads((EVALUATION / "gold.json").read_text(encoding="utf-8"))["results"]["C04.1"]
        self.assertEqual(result["status"], "answer", result)
        self.assertEqual(result["context"], scope)
        self.assertEqual(result["previous_month"], "2010-01")
        self.assertEqual(result["by"], gold["by"])
        self.assertEqual([row["rank"] for row in result["rows"]], [1, 2, 3, 4, 5])
        self.assertEqual([{field: row[field] for field in C04_FIELDS} for row in result["rows"]], gold["rows"])

    def test_prior_only_sku_has_a_negative_delta_and_empty_current_period(self):
        result = query_product_ranking(month="2010-02", country="United Kingdom", sku="21780")
        self.assertEqual(result["status"], "answer")
        self.assertEqual(result["context"], {"month": "2010-02", "country": "United Kingdom", "sku": "21780"})
        [row] = result["rows"]
        self.assertEqual((row["key"], row["previous"], row["current"], row["delta"]), ("21780", "1079.92", "0.00", "-1079.92"))
        self.assertTrue(row["previous_has_records"])
        self.assertFalse(row["current_has_records"])

    def test_answer_without_drag_is_distinct_from_no_data(self):
        scope = {"month": "2010-02", "sku": "84964B"}
        positive = query_product_ranking(**scope, country="United Kingdom")
        self.assertEqual(positive["status"], "answer")
        self.assertEqual(positive["rows"], [])
        self.assertIn("没有净销售额下降的商品", positive["message"])
        empty = query_product_ranking(**scope, country="France")
        self.assertEqual(empty["status"], "no_data")
        self.assertEqual(empty["rows"], [])

    def test_ties_are_cut_at_five_and_current_only_returns_can_rank(self):
        with closing(duckdb.connect()) as db:
            db.execute("""
                CREATE TABLE fact_sales (
                    stock_code VARCHAR, invoice_date DATE, country VARCHAR, line_type VARCHAR, amount DECIMAL(24, 6)
                );
                CREATE TABLE dim_product (stock_code VARCHAR, description VARCHAR);
            """)
            rows = [(f"SKU-{letter}", "2010-01-06", "Test", "sale", 10) for letter in "FEDCBA"]
            rows += [
                ("RETURNED", "2010-02-10", "Test", "return", -10),
                ("NEW-SALE", "2010-02-11", "Test", "sale", 10),
                ("OTHER-COUNTRY", "2010-01-06", "Elsewhere", "sale", 100),
            ]
            db.executemany("INSERT INTO fact_sales VALUES (?, ?, ?, ?, ?)", rows)
            limits = [date(2010, 1, 1), date(2010, 2, 1), date(2010, 3, 1)]
            ranking = db.execute(PRODUCT_RANKING, [*limits, "Test", None]).fetchall()
            self.assertEqual([row[1] for row in ranking], ["RETURNED", "SKU-A", "SKU-B", "SKU-C", "SKU-D"])
            self.assertEqual((ranking[0][3], ranking[0][4], ranking[0][5]), (0, -10, -10))
            self.assertEqual((ranking[0][6], ranking[0][7]), (False, True))
            self.assertTrue(all(row[5] == -10 for row in ranking))

    def test_invalid_scope_uses_the_monthly_validation(self):
        self.assertEqual(query_product_ranking(month="2011-12")["status"], "out_of_range")
        self.assertEqual(query_product_ranking(month="2010-02", sku="UNKNOWN-SKU")["status"], "clarify")


if __name__ == "__main__":
    unittest.main()
