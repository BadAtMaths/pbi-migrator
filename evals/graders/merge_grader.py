"""Grade `pbimig merge-translations` on evals/datasets/merge_cases.jsonl: which AI answers may enter the app?

The folder is tiny_sales with one change: the table visual shows region, [Total Sales] (a rule can translate it) and
[Margin %] = MEDIAN(sales[profit]) (no rule: the AI's job). Each case plays the AI: it writes the answer file, then the
command runs and we look only at files:
    translated   the SQL is in the app and translations.json says translated_by "ai"
    blocked      no SQL, and the AI's reason is kept
    rejected     no SQL, the visual still waits, and the next request tells the AI what was wrong
A case changes a correct answer with "replace", or gives its own "sql" / "answers" / "raw" file text.
"""

import json
import shutil
from pathlib import Path

VISUAL = "visual:table01"
GOOD_SQL = ('SELECT * FROM (SELECT store.region AS "region", SUM(sales.amount) AS "total_sales", '
            'MEDIAN(sales.profit) AS "margin_pct" FROM sales LEFT JOIN store ON sales.store_id = store.store_id '
            'WHERE {{store_region}} GROUP BY store.region) AS v '
            'WHERE NOT ("total_sales" IS NULL AND "margin_pct" IS NULL) ORDER BY "region"')
MEASURE = '            {\n              "field": {\n                "Measure": {'
TOTAL_SALES = MEASURE + """
                  "Expression": {"SourceRef": {"Entity": "sales"}},
                  "Property": "Total Sales"
                }
              },
              "queryRef": "sales.Total Sales"
            },
"""


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    if text.count(old) != 1:
        raise ValueError(f"case setup: {old[:60]!r} found {text.count(old)} times in {path.name}")
    path.write_text(text.replace(old, new), encoding="utf-8")


def prepare(root: Path) -> Path:
    """The migration folder after `translate-rules`: one visual waits for the AI."""
    from pbimig.check_fields import run_check_fields
    from pbimig.migration_folder import create_migration
    from pbimig.parse_pbip import parse
    from pbimig.translate_rules import translate_all

    fixture = Path(__file__).parents[1] / "fixtures" / "dev" / "tiny_sales"
    base = create_migration("merge-base", fixture / "pbip", fixture / "migration_config.yaml", fixture / "policy.yaml",
                            root, golden=fixture / "golden", snowflake_columns=fixture / "snowflake_columns.csv")
    pbip = base / "input" / "pbip"
    edit(next(pbip.rglob("sales.tmdl")), "DIVIDE(\n\t\t\t    [Total Profit],\n\t\t\t    [Total Sales]\n\t\t\t)",
         "MEDIAN(sales[profit])")
    edit(next(pbip.rglob("table01/visual.json")), MEASURE, TOTAL_SALES + MEASURE)
    parse(pbip, base / "parsed")
    run_check_fields(base)
    translate_all(base / "parsed", base / "output")
    return base


def answer_text(case: dict) -> str | None:
    if case.get("no_file"):
        return None
    if "raw" in case:
        return case["raw"]
    if "answers" in case:
        return json.dumps(case["answers"])
    sql = case.get("sql", GOOD_SQL)
    for old, new in case.get("replace", []):
        if old not in sql:
            raise ValueError(f"case setup: {old!r} not in the SQL")
        sql = sql.replace(old, new)
    return json.dumps([{"visual": VISUAL, "status": "translated", "sql": sql, "reason": None}])


def app_files(folder: Path) -> dict:
    return {p.name: p.read_text(encoding="utf-8") for p in (folder / "output" / "app" / "sql").glob("*.sql")}


def grade(case: dict, base: Path, work: Path) -> dict:
    from pbimig import main

    folder = work / case["id"]
    shutil.copytree(base, folder)
    before = app_files(folder)
    text = answer_text(case)
    if text is not None:
        (folder / "output" / "model" / "batch_01.result.json").write_text(text, encoding="utf-8")
    try:
        code = main(["merge-translations", "--folder", folder.as_posix()])
    except SystemExit:
        return {"passed": False, "reason": "merge-translations does not exist yet"}

    data = json.loads((folder / "output" / "translations.json").read_text(encoding="utf-8"))
    entry = next(v for v in data["visuals"] if v["id"] == VISUAL)
    queries = json.loads((folder / "output" / "app" / "sql" / "queries.json").read_text(encoding="utf-8"))
    has_query = VISUAL in {q["visual"] for q in queries.values()}
    request = folder / "output" / "model" / "batch_01.request.json"
    waiting = {r["visual"]: r for r in json.loads(request.read_text(encoding="utf-8"))} if request.is_file() else {}
    after, expected = app_files(folder), case["expected"]
    problems = []
    if {n: after.get(n) for n in before} != before:
        problems.append("a query made by the rules was changed")
    got = {"translated": "translated", "blocked": "blocked", "no_rule": "rejected"}.get(entry["status"], entry["status"])
    if got != expected:
        problems.append(f"got {got}, expected {expected} ({entry.get('reason')}; {waiting.get(VISUAL, {}).get('problems')})")
    elif (len(after) > len(before), has_query) != (expected == "translated",) * 2:
        problems.append(f"{expected}, but SQL file written: {len(after) > len(before)}, in queries.json: {has_query}")
    elif expected == "rejected":
        told = " ".join(waiting.get(VISUAL, {}).get("problems") or [])
        if case["problem"].lower() not in told.lower():
            problems.append(f"rejected for the wrong reason: {told!r}, expected {case['problem']!r}")
    elif expected == "translated" and entry.get("translated_by") != "ai":
        problems.append(f"translated_by is {entry.get('translated_by')!r}")
    elif expected == "blocked" and case["problem"] not in entry["reason"]:
        problems.append(f"the AI's reason was lost: {entry['reason']!r}")
    if code != (1 if expected == "rejected" else 0):
        problems.append(f"exit code {code}")
    return {"passed": not problems, "reason": "; ".join(problems) or "ok"}
