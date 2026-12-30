"""Serve the unchanged ChatBI app with a request-local metric SQL audit."""

import argparse
from contextvars import ContextVar
from hashlib import file_digest
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

import duckdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from chatbi import monthly, ranking, webapp
from chatbi.model_intent import ChatIntentModel


metric_queries = ContextVar("metric_queries", default=None)


class AuditedConnection:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, *args, **kwargs):
        count = metric_queries.get()
        if count is not None and sql in (monthly.MONTHLY_TOTALS, ranking.PRODUCT_RANKING):
            metric_queries.set(count + 1)
        return self.connection.execute(sql, *args, **kwargs)

    def close(self):
        self.connection.close()


def audited_connect(*args, **kwargs):
    return AuditedConnection(duckdb.connect(*args, **kwargs))


class AuditedHandler(webapp.MonthlyHandler):
    def do_GET(self):
        if urlsplit(self.path).path == "/api/eval-audit":
            self.send_json(200, self.server.audit)
        else:
            super().do_GET()

    def do_POST(self):
        token = metric_queries.set(0 if urlsplit(self.path).path == "/api/chat" else None)
        try:
            super().do_POST()
        finally:
            metric_queries.reset(token)

    def end_headers(self):
        count = metric_queries.get()
        if count is not None:
            self.send_header("X-ChatBI-Eval-Metric-Queries", str(count))
        super().end_headers()


def fingerprint(path):
    with path.open("rb") as data:
        return file_digest(data, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "warehouse.duckdb")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--intent-mode", choices=("rule", "model"), required=True)
    parser.add_argument("--model-binary", type=Path)
    parser.add_argument("--model-weights", type=Path)
    args = parser.parse_args()
    model = ChatIntentModel.from_env(args.db) if args.intent_mode == "model" else None
    audit = {"warehouse_sha256": fingerprint(args.db)}
    if model:
        if args.model_binary is None or args.model_weights is None:
            parser.error("Model replay requires --model-binary and --model-weights.")
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        version = subprocess.run(
            [str(args.model_binary.resolve()), "--version"],
            cwd=args.model_binary.resolve().parent, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", check=True, **options,
        ).stdout.strip()
        audit["model"] = {
            "runtime_version": next((line for line in version.splitlines() if "version:" in line), version),
            "runtime_sha256": fingerprint(args.model_binary),
            "weights_sha256": fingerprint(args.model_weights),
        }

    # Replace only the reference to the connector used by monthly/ranking queries.
    monthly.duckdb = SimpleNamespace(connect=audited_connect, Error=duckdb.Error)
    with webapp.MonthlyServer(args.port, args.db, intent_model=model) as server:
        server.RequestHandlerClass = AuditedHandler
        server.audit = audit
        print(f"Audited ChatBI at http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
