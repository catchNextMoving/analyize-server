"""Read-only catalog preflight using the configured search database credentials."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.postgres import PostgresConnectionFactory  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.market_data.adapters.catalog_contract import audit_catalog  # noqa: E402
from app.shared.external_io import RepositoryError  # noqa: E402


def main() -> int:
    factory = PostgresConnectionFactory(get_settings())
    try:
        rows = factory.run_read(
            audit_catalog, operation_name="catalog_classification_audit"
        )
        print(json.dumps(rows))
        return int(
            any(
                row.get(key, 0)
                for row in rows
                for key in ("missing", "noncanonical", "invalid")
            )
        )
    except RepositoryError as exc:
        print(f"catalog audit failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    finally:
        factory.close()


if __name__ == "__main__": raise SystemExit(main())  # fmt: skip # noqa: E701
