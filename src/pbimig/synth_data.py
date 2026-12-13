"""Synthetic data for the prototype_synthetic mode: one CSV per model table.

    uv run pbimig synth-data [--parsed parsed] [--out output/app/synthetic] [--seed 42]

Made up from DEFINITIONS only (column types, relationships, filter values in the report), never from
report data. Deterministic: the same parsed files and seed give byte-identical CSVs.
    - Keys on the "one" side of a relationship are unique; foreign keys only use existing keys,
      so joins return rows.
    - Values used by report/page/visual filters are included, so filtered visuals are not empty.
    - A few blanks (2%) in non-key columns exercise Power BI's BLANK behaviour.
Calculated tables, calculation groups and field parameters get no CSV (they are blocked or built as views).
Calculated columns get made-up values of their type: they are NOT computed from their DAX expression.
"""

import csv
import datetime
import hashlib
import json
import random
import re
from pathlib import Path

from pbimig.dax_rules.to_sql import NoRule
from pbimig.translate_rules import filter_to_request

FACT_ROWS = 200
DIM_ROWS = 12
BLANK_RATE = 0.02
BASE_DATE = datetime.date(2024, 1, 1)
DATE_DAYS = 731  # 2024-01-01 .. 2025-12-31: two full years for time-intelligence measures
POOL_SIZE = 5    # distinct made-up values per text column (plus any filter values)
SAFE_NAME = re.compile(r"^[A-Za-z0-9 _-]+$")
DATE_TYPES = {"datetime", "date"}
INT_TYPES = {"int64", "integer", "whole"}
NUMBER_TYPES = {"double", "decimal", "currency"}


class SynthError(Exception):
    """Synthetic data cannot be generated; the message says why."""


def table_rng(seed: int, table: str) -> random.Random:
    # One generator per table, so adding a table never changes the others' data.
    return random.Random(int(hashlib.sha256(f"{seed}:{table}".encode()).hexdigest()[:16], 16))


def relationship_keys(relationships: list[dict]) -> tuple[set, dict]:
    """Key columns (the "one" side) and foreign keys {(table, column): (key table, key column)}."""
    keys, fks = set(), {}
    for rel in relationships:
        if rel.get("to_cardinality") != "one":
            continue  # many-to-many: no key to respect
        key = (rel["to_table"], rel["to_column"])
        keys.add(key)
        fks[(rel["from_table"], rel["from_column"])] = key
    return keys, fks


def filter_values(report: dict) -> dict:
    """{(table, column): [values]} used by report, page and visual filters."""
    found: dict = {}
    filters = list(report.get("report_filters", []))
    for item in report.get("pages", []) + report.get("visuals", []):
        filters += item.get("filters", [])
    for f in filters:
        try:
            spec = filter_to_request(f)
        except NoRule:
            continue  # Top N, relative dates, ...: nothing simple to seed
        if spec:
            found.setdefault((spec["table"], spec["column"]), set()).update(spec["values"])
    return {k: sorted(v, key=str) for k, v in found.items()}


def ordered_tables(tables: list[dict], fks: dict) -> list[dict]:
    """Key tables before the tables that point to them (a cycle is broken by name order)."""
    by_name = {t["name"]: t for t in tables}
    needs = {name: {kt for (ft, _), (kt, _) in fks.items() if ft == name and kt != name and kt in by_name}
             for name in by_name}
    done, order = set(), []
    while len(order) < len(by_name):
        ready = sorted(n for n in by_name if n not in done and needs[n] <= done)
        ready = ready or [sorted(n for n in by_name if n not in done)[0]]
        for name in ready:
            done.add(name)
            order.append(by_name[name])
    return order


def fmt_date(day: int) -> str:
    return (BASE_DATE + datetime.timedelta(days=day)).isoformat()


def key_values(col: dict, n: int) -> list:
    kind = str(col["data_type"]).lower()
    if kind in DATE_TYPES:
        return [fmt_date(i) for i in range(n)]
    if kind in INT_TYPES or kind in NUMBER_TYPES:
        return list(range(1, n + 1))
    return [f"{col['name']}_{i:03d}" for i in range(1, n + 1)]


def random_value(rng: random.Random, kind: str):
    if kind in DATE_TYPES:
        return fmt_date(rng.randrange(DATE_DAYS))
    if kind in INT_TYPES:
        return rng.randint(1, 100)
    if kind in NUMBER_TYPES:
        return round(rng.uniform(1, 1000), 2)
    if kind == "boolean":
        return rng.choice(["true", "false"])
    return None


def column_values(rng: random.Random, col: dict, n: int, seeded: list) -> list:
    """Values for an ordinary column. Text (and any filtered column) cycles through a small pool so
    every pool value appears; numbers and dates are random. A few values are blank."""
    kind = str(col["data_type"]).lower()
    is_text = kind not in DATE_TYPES | INT_TYPES | NUMBER_TYPES | {"boolean"}
    if is_text or seeded:
        made_up = ([f"{col['name']} {k}" for k in range(1, POOL_SIZE + 1)] if is_text
                   else [random_value(rng, kind) for _ in range(POOL_SIZE)])
        pool = list(seeded) + [v for v in made_up if v not in seeded]
        values = [pool[i % len(pool)] for i in range(n)]
        rng.shuffle(values)
    else:
        values = [random_value(rng, kind) for _ in range(n)]
    return [("" if rng.random() < BLANK_RATE else v) for v in values]


def is_dimension(table: str, keys: set) -> bool:
    return any(t == table for t, _ in keys)


def table_rows(table: dict, rng: random.Random, keys: set, fks: dict, generated: dict, seeded: dict) -> dict:
    name = table["name"]
    date_key = any((name, c["name"]) in keys and str(c["data_type"]).lower() in DATE_TYPES for c in table["columns"])
    n = DATE_DAYS if date_key else DIM_ROWS if is_dimension(name, keys) else FACT_ROWS
    n = max(n, max((len(v) for (t, _), v in seeded.items() if t == name), default=0))
    data = {}
    for col in table["columns"]:
        ref = (name, col["name"])
        if ref in keys:
            data[col["name"]] = key_values(col, n)
        elif ref in fks and fks[ref] in generated:
            target = [v for v in generated[fks[ref]] if v != ""]
            data[col["name"]] = [rng.choice(target) for _ in range(n)]
        else:
            data[col["name"]] = column_values(rng, col, n, seeded.get(ref, []))
    for col in table["columns"]:
        generated[(name, col["name"])] = data[col["name"]]
    return data


def write_csv(path: Path, data: dict) -> int:
    columns = list(data)
    rows = list(zip(*(data[c] for c in columns))) if columns else []
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(rows)
    return len(rows)


def synth_all(parsed_dir: Path, out_dir: Path, seed: int = 42) -> dict:
    model = json.loads((parsed_dir / "model.json").read_text(encoding="utf-8"))
    report = json.loads((parsed_dir / "report.json").read_text(encoding="utf-8"))
    tables = [t for t in model["tables"] if not (t.get("is_calculated_table") or t.get("is_calculation_group")
                                                   or any(c.get("is_field_parameter") for c in t["columns"]))]
    unsafe = [t["name"] for t in tables if not SAFE_NAME.match(t["name"])]
    if unsafe:
        raise SynthError(f"table names that cannot be file names: {unsafe}")
    keys, fks = relationship_keys(model["relationships"])
    seeded = filter_values(report)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.csv"):
        old.unlink()  # a table removed from the model must not leave stale data behind
    generated, manifest = {}, {}
    for table in ordered_tables(tables, fks):
        data = table_rows(table, table_rng(seed, table["name"]), keys, fks, generated, seeded)
        rows = write_csv(out_dir / f"{table['name']}.csv", data)
        manifest[table["name"]] = {"file": f"{table['name']}.csv", "rows": rows,
                                   "made_up_calculated_columns": sorted(c["name"] for c in table["columns"]
                                                                        if c.get("is_calculated"))}
    result = {"seed": seed, "tables": manifest,
              "note": "SYNTHETIC data generated from model definitions. Not real data; numbers mean nothing."}
    (out_dir / "manifest.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n",
                                           encoding="utf-8", newline="\n")
    return result
