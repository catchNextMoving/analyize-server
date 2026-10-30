from typing import Any

from app.shared.external_io import RepositoryInvalidResponse

CLASSIFICATION_COLUMNS = ("asset_class", "instrument_type", "product_form")


def audit_catalog(connection: Any) -> list[dict[str, Any]]:
    """Read-only deployment preflight; never infer classifications from a venue."""
    columns = connection.execute(
        "select column_name from information_schema.columns "
        "where table_schema = current_schema() and table_name = 'market_symbol'"
    ).fetchall()
    missing = set(CLASSIFICATION_COLUMNS) - {row["column_name"] for row in columns}
    if missing:
        raise RepositoryInvalidResponse(
            f"catalog classification columns missing: {', '.join(sorted(missing))}"
        )
    violations = []
    for column in CLASSIFICATION_COLUMNS:
        row = connection.execute(
            f"select count(*) filter (where {column} is null or btrim({column}) = '') as missing, "
            f"count(*) filter (where {column} <> lower(btrim({column}))) as noncanonical "
            "from market_symbol"
        ).fetchone()
        violations.append({"column": column, **row})
    invalid_product_forms = connection.execute(
        "select count(*) as invalid from market_symbol "
        "where product_form not in ('cash', 'derivative', 'unknown')"
    ).fetchone()["invalid"]
    violations[-1]["invalid"] = invalid_product_forms
    return violations
