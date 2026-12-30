"""Command line entry point for the first ChatBI feature."""

import argparse
import json
from pathlib import Path

import duckdb

from .intents import ask_monthly_sales
from .model_intent import ChatIntentModel
from .monthly import query_monthly_sales
from .warehouse import DEFAULT_DATABASE, build_warehouse
from .webapp import serve


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DATABASE, help="DuckDB database path")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build", help="Build and validate the pinned Retail warehouse")
    web = commands.add_parser("serve", help="Start the monthly sales dashboard on localhost")
    web.add_argument("--port", type=int, default=8765)
    web.add_argument("--intent-mode", choices=("rule", "model"), default="rule", help="Question interpretation mode")
    monthly = commands.add_parser("monthly", help="Query a confirmed month and filter scope")
    ask = commands.add_parser("ask", help="Route a supported Chinese question")
    for command in (monthly, ask):
        command.add_argument("--country", help="Canonical fact_sales country value")
        command.add_argument("--sku", help="Canonical product code")
    monthly.add_argument("--month", required=True, help="Selected month (YYYY-MM)")
    monthly.add_argument("--focus", choices=("net_delta", "return_delta", "return_impact"), default="net_delta")
    ask.add_argument("--month", default="2010-02", help="Confirmed dashboard month (YYYY-MM)")
    ask.add_argument("question")
    args = parser.parse_args()

    if args.command == "serve":
        try:
            model = ChatIntentModel.from_env(args.db) if args.intent_mode == "model" else None
            serve(args.port, args.db, intent_model=model)
        except (OSError, OverflowError, ValueError, duckdb.Error) as error:
            parser.exit(1, f"Could not start the dashboard: {error}\n")
        return 0

    if args.command == "build":
        try:
            rows = build_warehouse(args.db)
        except (OSError, ValueError, duckdb.Error) as error:
            parser.exit(1, f"Warehouse build failed: {error}\n")
        print(json.dumps({"database": str(args.db.resolve()), "fact_sales_rows": rows}))
        return 0

    if args.command == "monthly":
        result = query_monthly_sales(
            month=args.month, country=args.country, sku=args.sku, focus=args.focus, database=args.db
        )
    else:
        result = ask_monthly_sales(
            args.question, confirmed_month=args.month, country=args.country, sku=args.sku, database=args.db
        )

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["status"] == "query_error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
