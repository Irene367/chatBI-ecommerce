"""HTTP integration checks over the real local warehouse and query service."""

import json
from pathlib import Path
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from chatbi.warehouse import DEFAULT_DATABASE
from chatbi.webapp import MonthlyServer


class MonthlyWebAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not DEFAULT_DATABASE.is_file():
            raise RuntimeError("Build the Retail warehouse with python -m chatbi build before running tests.")
        cls.server = MonthlyServer(0)
        cls.addClassCleanup(cls.server.server_close)
        worker = Thread(target=cls.server.serve_forever, daemon=True)
        worker.start()
        cls.addClassCleanup(cls.server.shutdown)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    def get_json(self, path, **params):
        url = self.base + path + ("?" + urlencode(params) if params else "")
        try:
            response = urlopen(url, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def test_page_and_assets_are_available(self):
        for route, text in [
            ("/", "月度净销售额拆解"),
            ("/styles.css", ".filters"),
            ("/app.js", "/api/monthly?"),
        ]:
            with self.subTest(route=route), urlopen(self.base + route, timeout=5) as response:
                self.assertIn(text, response.read().decode("utf-8"))

    def test_filter_choices_are_from_the_warehouse(self):
        status, data = self.get_json("/api/filters")
        self.assertEqual(status, 200)
        self.assertEqual(data["default_month"], "2010-02")
        self.assertEqual((data["months"][0], data["months"][-1]), ("2010-01", "2011-11"))
        self.assertIn("United Kingdom", data["countries"])
        self.assertTrue(any(item["code"] == "85123A" and item["name"] for item in data["skus"]))

    def test_default_query_matches_c01(self):
        status, result = self.get_json("/api/monthly", month="2010-02")
        gold_path = Path(__file__).resolve().parents[1] / "evaluation" / "gold.json"
        expected = json.loads(gold_path.read_text(encoding="utf-8"))["results"]["C01.1"]
        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "answer")
        for key in ("net_delta", "gross_delta", "return_impact", "previous_month"):
            self.assertEqual(result[key], expected[key])

    def test_combined_filters_and_no_data(self):
        status, result = self.get_json("/api/monthly", month="2010-02", country="United Kingdom", sku="21780")
        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "answer")
        self.assertEqual(result["context"], {"month": "2010-02", "country": "United Kingdom", "sku": "21780"})
        self.assertEqual(result["previous"]["net_sales"], "1079.92")
        self.assertFalse(result["current"]["has_records"])
        status, result = self.get_json("/api/monthly", month="2010-02", country="France", sku="84964B")
        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "no_data")
        self.assertNotIn("current", result)

    def test_ranking_payload_matches_c04_and_combined_filters(self):
        status, data = self.get_json("/api/monthly", month="2010-02")
        ranking = data["product_ranking"]
        gold_path = Path(__file__).resolve().parents[1] / "evaluation" / "gold.json"
        expected = json.loads(gold_path.read_text(encoding="utf-8"))["results"]["C04.1"]
        self.assertEqual(status, 200)
        self.assertEqual(ranking["context"], data["context"])
        self.assertEqual(ranking["previous_month"], data["previous_month"])
        fields = ("key", "previous", "current", "delta")
        self.assertEqual([{field: row[field] for field in fields} for row in ranking["rows"]], expected["rows"])

        _, filtered = self.get_json("/api/monthly", month="2010-02", country="United Kingdom", sku="21780")
        self.assertEqual(filtered["product_ranking"]["context"], filtered["context"])
        [row] = filtered["product_ranking"]["rows"]
        self.assertEqual(row["key"], "21780")
        self.assertFalse(row["current_has_records"])

        _, empty = self.get_json("/api/monthly", month="2010-02", country="France", sku="84964B")
        self.assertEqual(empty["product_ranking"]["status"], "no_data")
        self.assertEqual(empty["product_ranking"]["rows"], [])


    def test_chat_endpoint_inherits_the_selected_sku_and_return_impact(self):
        def post(**payload):
            request = Request(
                self.base + "/api/chat", data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request, timeout=5) as response:
                return json.load(response)

        selected = post(action="select_sku", sku="85123A")
        self.assertEqual(selected["status"], "selection_applied")
        first = post(action="ask", question="其中退货影响多少？", state=selected["state"])
        uk = post(action="ask", question="只看英国呢？", state=first["state"])
        self.assertEqual(first["result"]["primary"]["amount"], "7.50")
        self.assertEqual(uk["result"]["primary"]["amount"], "25.20")
        self.assertEqual(uk["query_context"], {**first["query_context"], "country": "United Kingdom"})
        self.assertEqual(uk["query"], first["query"])


    def test_invalid_month_returns_a_clear_status(self):
        status, result = self.get_json("/api/monthly", month="2011-12")
        self.assertEqual(status, 400)
        self.assertEqual(result["status"], "out_of_range")


if __name__ == "__main__":
    unittest.main()
