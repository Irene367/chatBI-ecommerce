"""Local web entry point for the monthly sales view."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from .conversation import handle_chat
from .details import query_invoice_details
from .monthly import FIRST_COMPARISON, LAST_COMPARISON, month_start, query_monthly_sales, shift_month
from .ranking import query_product_ranking
from .warehouse import DEFAULT_DATABASE


STATIC = Path(__file__).with_name("web")
DEFAULT_MONTH = "2010-02"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/conversation.js": ("conversation.js", "text/javascript; charset=utf-8"),
    "/invoice-details.js": ("invoice-details.js", "text/javascript; charset=utf-8"),
}


def filter_options(database: Path) -> dict:
    with closing(duckdb.connect(str(database), read_only=True)) as connection:
        countries = connection.execute(
            "SELECT DISTINCT country FROM fact_sales WHERE country IS NOT NULL AND country <> '' ORDER BY country"
        ).fetchall()
        products = connection.execute(
            "SELECT stock_code, description FROM dim_product ORDER BY stock_code"
        ).fetchall()

    month = month_start(FIRST_COMPARISON)
    last = month_start(LAST_COMPARISON)
    months = []
    while month <= last:
        months.append(month.isoformat()[:7])
        month = shift_month(month, 1)
    return {
        "default_month": DEFAULT_MONTH,
        "months": months,
        "countries": [row[0] for row in countries],
        "skus": [{"code": code, "name": name} for code, name in products],
    }


class MonthlyServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, database: Path = DEFAULT_DATABASE, *, intent_model=None):
        self.database = database
        self.intent_model = intent_model
        super().__init__(("127.0.0.1", port), MonthlyHandler)


class MonthlyHandler(BaseHTTPRequestHandler):
    def send_content(self, status: int, content_type: str, content: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, status: int, payload: dict) -> None:
        self.send_content(status, "application/json; charset=utf-8", json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def do_GET(self) -> None:
        target = urlsplit(self.path)
        if target.path in ASSETS:
            name, content_type = ASSETS[target.path]
            self.send_content(200, content_type, (STATIC / name).read_bytes())
        elif target.path == "/api/filters":
            try:
                self.send_json(200, filter_options(self.server.database))
            except duckdb.Error:
                self.send_json(503, {"status": "query_error", "message": "无法读取筛选选项，请确认本地数据仓库已构建后重试。"})
        elif target.path == "/api/monthly":
            self.send_monthly(target.query)
        elif target.path == "/api/intent":
            model = self.server.intent_model
            self.send_json(200, {"source": "model", **model.metadata()} if model else {"source": "rule"})
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path not in ("/api/chat", "/api/invoice-details"):
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                raise ValueError("请求大小无效。")
            payload = json.loads(self.rfile.read(length))
            if path == "/api/chat":
                result = handle_chat(payload, database=self.server.database, intent_model=self.server.intent_model)
            else:
                result = query_invoice_details(payload, database=self.server.database)
        except (ValueError, UnicodeError) as error:
            self.send_json(400, {"status": "clarify", "message": str(error)})
            return
        self.send_json(503 if result["status"] in ("query_error", "intent_error") else 200, result)


    def send_monthly(self, query: str) -> None:
        allowed = {"month", "country", "sku"}
        try:
            parameters = parse_qs(query, keep_blank_values=True, max_num_fields=len(allowed))
            if not parameters.keys() <= allowed or any(len(values) != 1 for values in parameters.values()):
                raise ValueError("Unexpected filter parameters")
        except ValueError:
            self.send_json(400, {"status": "clarify", "message": "请提供一组有效的月份、国家和 SKU。"})
            return

        scope = {name: (values[0] or None) for name, values in parameters.items()}
        month = scope.pop("month", None)
        result = query_monthly_sales(month=month, database=self.server.database, **scope)
        if result["status"] == "answer":
            result["product_ranking"] = query_product_ranking(month=month, database=self.server.database, **scope)
        elif result["status"] == "no_data":
            result["product_ranking"] = {**result, "by": "sku", "rows": []}
        status = {"query_error": 503, "clarify": 400, "out_of_range": 400}.get(result["status"], 200)
        self.send_json(status, result)


def serve(port: int, database: Path = DEFAULT_DATABASE, *, intent_model=None) -> None:
    with MonthlyServer(port, database, intent_model=intent_model) as server:
        print(f"ChatBI: http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return
