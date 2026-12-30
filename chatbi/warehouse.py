"""Build the local DuckDB warehouse from the pinned Retail snapshot."""

from contextlib import closing
from hashlib import file_digest
from pathlib import Path
from uuid import uuid4

import duckdb


ROOT = Path(__file__).resolve().parent.parent
RETAIL = ROOT / "data" / "retail"
DEFAULT_DATABASE = ROOT / "data" / "warehouse.duckdb"
PARQUET_SHA256 = "e663c2efcdea7fcd08263dd98f6048a74a4bf8971ec4dbec262e46575a036759"
SQL_STAGES = ("01_staging.sql", "02_dimensions.sql", "03_facts.sql")
EXPECTED_COUNTS = (1_032_918, 1_014_945, 17_973)

CHECK_FACTS = """
SELECT count(*),
       count(*) FILTER (WHERE line_type = 'sale' AND quantity > 0 AND amount > 0),
       count(*) FILTER (WHERE line_type = 'return' AND quantity < 0 AND amount < 0),
       count(*) FILTER (
           WHERE invoice IS NULL OR invoice_date IS NULL OR stock_code IS NULL
              OR amount IS NULL OR CAST(amount AS DECIMAL(24, 6)) <> round(CAST(amount AS DECIMAL(24, 6)), 2)
       )
FROM fact_sales
"""


def build_warehouse(database: Path = DEFAULT_DATABASE) -> int:
    """Build and validate a new database before replacing the local copy."""
    source = RETAIL / "online_retail_ii.parquet"
    with source.open("rb") as file:
        if file_digest(file, "sha256").hexdigest() != PARQUET_SHA256:
            raise ValueError("Retail Parquet does not match the pinned data snapshot.")

    database = database.resolve()
    database.parent.mkdir(parents=True, exist_ok=True)
    candidate = database.with_name(f".retail-build-{uuid4().hex}.duckdb")
    try:
        with closing(duckdb.connect(str(candidate))) as connection:
            connection.execute("CREATE TEMP TABLE raw_lines AS SELECT * FROM read_parquet(?)", [str(source)])
            for stage in SQL_STAGES:
                connection.execute((RETAIL / "sql" / stage).read_text(encoding="utf-8"))
            facts, sales, returns, invalid = connection.execute(CHECK_FACTS).fetchone()
            if (facts, sales, returns) != EXPECTED_COUNTS or invalid:
                raise ValueError(f"Retail fact validation failed: {(facts, sales, returns, invalid)}")
            connection.execute("DROP TABLE stg_lines")
        candidate.replace(database)
    finally:
        candidate.unlink(missing_ok=True)
    return facts
