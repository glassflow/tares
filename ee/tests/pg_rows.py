# Tares enterprise licence, see ee/LICENSE
"""How many rows of a table a request's statements read on Postgres, from EXPLAIN ANALYZE (TR-1856).

A statement counter says how often a route goes to the database, not how much of a table it walks. This
runs each read statement a route made again under `EXPLAIN (ANALYZE, FORMAT JSON)` and adds up, over every
plan node that reads the table:

- `rows`: the table rows fetched from the heap: what a sequential, bitmap or index scan returned or
  filtered out, times its loops, and an index-only scan's heap fetches;
- `entries`: the index entries an index or index-only scan returned or filtered out, times its loops.

A walk that jumps from key to key in an index (the Crew page's skip scan) reads a few index entries per
key and one row per key; a walk through the table reads a row per row. Run VACUUM on the table first, so
an index-only scan reads no heap.
"""
from __future__ import annotations

import json

_READ = ("select", "with")


def _nodes(plan: dict):
    yield plan
    for child in plan.get("Plans") or []:
        yield from _nodes(child)


def reads_of(node: dict, table: str) -> tuple[int, int]:
    """(rows, entries) one plan node reads of `table`."""
    if node.get("Relation Name") != table:
        return 0, 0
    loops = int(node.get("Actual Loops") or 0)
    seen = (int(node.get("Actual Rows") or 0) + int(node.get("Rows Removed by Filter") or 0)
            + int(node.get("Rows Removed by Index Recheck") or 0)) * loops
    kind = node.get("Node Type")
    if kind == "Index Only Scan":
        return int(node.get("Heap Fetches") or 0), seen
    if kind == "Index Scan":
        return seen, seen
    return seen, 0


def table_reads(conn, statements: list, table: str) -> dict:
    """{rows, entries, statements, scans} that `statements` ([(sql, parameters)], as SQLAlchemy's
    before_cursor_execute gives them) read of `table`, on `conn` (a SQLAlchemy connection to the same
    database). `scans` names each node that read it: its type and what it read."""
    out = {"rows": 0, "entries": 0, "statements": 0, "scans": []}
    for sql, params in statements:
        if not sql.lstrip().lower().startswith(_READ):
            continue
        got = conn.exec_driver_sql("EXPLAIN (ANALYZE, FORMAT JSON) " + sql, params or {}).scalar()
        plan = (json.loads(got) if isinstance(got, str) else got)[0]["Plan"]
        named = False
        for node in _nodes(plan):
            rows, entries = reads_of(node, table)
            if node.get("Relation Name") == table:
                named = True
                out["rows"] += rows
                out["entries"] += entries
                out["scans"].append(f"{node.get('Node Type')} {node.get('Index Name') or ''}".strip()
                                    + f": {rows} rows, {entries} entries")
        out["statements"] += 1 if named else 0
    return out
