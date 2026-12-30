"""Recompute the independent follow-up or generalization gold with the existing reference SQL."""

import argparse
from contextlib import closing
from hashlib import file_digest, sha256
import json
from pathlib import Path

import duckdb

from build_gold import build_result


HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=HERE.parent / "data" / "warehouse.duckdb")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--suite", choices=("follow-up", "generalization"), default="follow-up")
    args = parser.parse_args()
    cases = (HERE / f"{args.suite}-cases.json").read_bytes()
    manifest = json.loads(cases)
    with args.db.open("rb") as source:
        fingerprint = file_digest(source, "sha256").hexdigest()
    results = {}
    with closing(duckdb.connect(str(args.db), read_only=True)) as connection:
        for case in manifest["cases"]:
            for number, step in enumerate(case["steps"], 1):
                expected = step["expected"]
                if "reference" not in expected:
                    continue
                key = f"{case['id']}.{number}"
                results[key] = build_result(connection, expected)
                if step["action"] == "open_detail" and not results[key]["row_count"]:
                    raise ValueError(f"{key} needs real return invoice rows")
                if step["action"] == "select_sku":
                    raise ValueError(f"{key} should be graded by state, without SQL gold")
    result = {"version": manifest["version"], "warehouse_sha256": fingerprint, "results": results}
    if args.suite == "generalization":
        result["cases_sha256"] = sha256(cases).hexdigest()
    target = HERE / f"{args.suite}-gold.json"
    if args.check:
        if json.loads(target.read_text(encoding="utf-8")) != result:
            raise SystemExit("Follow-up gold differs from independent SQL results.")
    else:
        target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{'Verified' if args.check else 'Built'} {len(results)} gold steps from {len(manifest['cases'])} cases.")


if __name__ == "__main__":
    main()
