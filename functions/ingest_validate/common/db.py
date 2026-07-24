"""Thin helpers over the Catalyst Python SDK (zcatalyst-sdk).

Every function initializes the SDK inside its handler:
    import zcatalyst_sdk
    app = zcatalyst_sdk.initialize()          # inside a Catalyst function runtime
Then passes `app` into the run(...) entrypoints of these modules.

Data Store hard limits to respect (see README): ZCQL SELECT returns max 300
rows per query -> always paginate; bulk insert is max 5000 rows per call.
"""
from __future__ import annotations

from typing import Iterator

ZCQL_PAGE = 300          # max rows a ZCQL SELECT returns per call
INSERT_BATCH = 200       # insert_rows batch size (SDK per-call row cap is higher;
                         # 200 keeps request payloads small and retries cheap)


def zcql_all(app, query: str, page: int = ZCQL_PAGE) -> Iterator[dict]:
    """Yield every row of a ZCQL query, paginating with LIMIT offset, count."""
    offset = 1
    while True:
        rows = app.zcql().execute_query(f"{query} LIMIT {offset}, {page}")
        if not rows:
            return
        for r in rows:
            # ZCQL rows come back as {table_name: {col: val}} dicts
            yield next(iter(r.values())) if len(r) == 1 else r
        if len(rows) < page:
            return
        offset += page


def insert_rows(app, table: str, rows: list[dict]) -> int:
    """Batched insert; converts empty strings to None."""

    if not rows:
        return 0

    # Normalize empty strings to NULL
    for row in rows:
        for key, value in row.items():
            if isinstance(value, str) and value.strip() == "":
                row[key] = None

    t = app.datastore().table(table)
    n = 0

    for i in range(0, len(rows), INSERT_BATCH):
        batch = rows[i:i + INSERT_BATCH]
        t.insert_rows(batch)
        n += len(batch)

    return n


def truncate(app, table: str) -> None:
    """Delete-all for rebuildable gold/derived tables (idempotent pipeline steps)."""
    ids = [r["ROWID"] for r in zcql_all(app, f"SELECT ROWID FROM {table}")]
    t = app.datastore().table(table)
    for i in range(0, len(ids), INSERT_BATCH):
        t.delete_rows(ids[i:i + INSERT_BATCH])


def log_step(app, step: str, rows_in: int, rows_out: int, status: str = "OK") -> None:
    insert_rows(app, "PipelineRun", [{
        "StepName": step, "RowsIn": rows_in, "RowsOut": rows_out, "Status": status,
    }])
