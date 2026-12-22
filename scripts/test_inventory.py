#!/usr/bin/env python3
"""Generate TEST_INVENTORY.md from the tests themselves — never typed by hand.

    python scripts/test_inventory.py            # rewrite TEST_INVENTORY.md
    python scripts/test_inventory.py --check    # exit 1 if the committed file is stale

Sources, each the runner's own view so the totals match what it reports:

* the Python suites (tests/, tests_ui/) through pytest's collection
  (``--collect-only``), so parametrised cases count as pytest counts them;
  the description is the first line of each test function's docstring;
* the TypeScript suite (e2e-ts/) through ``npx playwright test --list``
  with the JSON reporter;
* the Postman collection through its JSON: one row per request, with the
  number of ``pm.test`` checks in its post-response script.

Run it from the repository root with the development requirements installed
and ``npm ci`` done in e2e-ts/. Nothing here starts a server or a browser.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from collections import Counter, OrderedDict, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "TEST_INVENTORY.md"
PYTHON_SUITES = ("tests", "tests_ui")
TS_DIR = ROOT / "e2e-ts"
POSTMAN = ROOT / "postman" / "Radius.postman_collection.json"

# ---------------------------------------------------------------- areas ---
# Area by file first; tests_ui/test_smoke.py is one file spanning most of
# the product, so its tests are placed by the words in their names.
AREAS: "OrderedDict[str, str]" = OrderedDict([
    ("search", "The search itself: request validation, the fan-out over airports in the radius, what a response contains, and what the page does with it — pending states, placeholders, filters, dates, parties."),
    ("ranking", "Scoring and ordering: true cost, door-to-door time, comfort, directness, weights and presets, ties and the \"why it wins\" line."),
    ("quota", "Living within a supplier's search allowance: the queue, burst slots, refusals with a countdown, busy versus failed airports, and what the page says about each."),
    ("caching", "The per-airport result cache and request coalescing: expiry, fresh-versus-cached, concurrent searches sharing one request."),
    ("supplier adapters", "Mapping a supplier's payload into the app's offers — on recorded, fictional fixtures only; the live APIs are never called."),
    ("pricing", "What a seat really costs: tickets per party, checked bags per passenger and segment, unknown versus included bags, parking and fuel."),
    ("location", "Where the traveller starts: geocoding, reverse geocoding, \"use my location\", the remembered start location and settings, and Forget."),
    ("hand-off", "The one link per result card to the airline or supplier: which kind is shown, how it is validated, what the note says, and that it never says \"book\"."),
    ("modes", "development, production and demo: which providers each may use, what demo mode shows, and that production refuses to start without its keys."),
    ("security", "The beta gate, security headers, CSP, escaping, constant-time comparison, and that keys never travel in URLs."),
    ("operations", "Health check, logging and the privacy of log lines, the production install."),
    ("fixture safety", "The sanitiser that recorded fixtures pass through before they may be committed."),
])

FILE_AREA = {
    "tests/test_search.py": "search",
    "tests/test_scoring.py": "ranking",
    "tests/test_quota.py": "quota",
    "tests/test_rate_limit.py": "quota",
    "tests/test_cache.py": "caching",
    "tests/test_duffel.py": "supplier adapters",
    "tests/test_duffel_contract.py": "supplier adapters",
    "tests/test_kiwi.py": "supplier adapters",
    "tests/test_party_bags.py": "pricing",
    "tests/test_geocode.py": "location",
    "tests/test_handoff.py": "hand-off",
    "tests/test_config.py": "modes",
    "tests/test_demo.py": "modes",
    "tests/test_auth_gate.py": "security",
    "tests/test_security_headers.py": "security",
    "tests/test_healthz.py": "operations",
    "tests/test_logging.py": "operations",
    "tests/test_capture_lib.py": "fixture safety",
    "tests_ui/test_demo.py": "modes",
}

# For tests_ui/test_smoke.py: first matching rule wins (order matters).
NAME_RULES = [
    (r"quota|busy_note|rate_limit", "quota"),
    (r"handoff|supplier|whatever_note", "hand-off"),
    (r"bag|price|cost|party|adults|travellers|best_badge|best_card|tie_", "pricing"),
    (r"csp", "security"),
    (r"remember|forget|stored|storage|first_visit|returning_visit|location|geo_button|place_name|town|use_my_location", "location"),
    (r"demo", "modes"),
    (r"ranking|comfort|weights|score", "ranking"),
    (r"provider|footer|prices_were_checked", "operations"),
]


def area_for(nodeid: str) -> str:
    file_part = nodeid.split("::", 1)[0]
    if file_part in FILE_AREA:
        return FILE_AREA[file_part]
    name = nodeid.split("::", 1)[1].lower() if "::" in nodeid else ""
    for pattern, area in NAME_RULES:
        if re.search(pattern, name):
            return area
    return "search"


# --------------------------------------------------------------- python ---
def pytest_nodeids() -> list[str]:
    env = dict(os.environ, APP_ENV="development")
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", *PYTHON_SUITES, "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=ROOT, env=env, capture_output=True, text=True, check=True,
    )
    ids = [line.strip() for line in proc.stdout.splitlines() if "::" in line]
    if not ids:
        sys.exit("pytest collected nothing:\n" + proc.stdout + proc.stderr)
    return ids


def docstring_index() -> dict[tuple[str, str], str]:
    """(file, function name) -> first line of the docstring, or ''."""
    index: dict[tuple[str, str], str] = {}
    for suite in PYTHON_SUITES:
        for path in sorted((ROOT / suite).glob("test_*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            rel = path.relative_to(ROOT).as_posix()
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                    doc = ast.get_docstring(node) or ""
                    index[(rel, node.name)] = doc.strip().splitlines()[0].strip() if doc else ""
    return index


def python_rows() -> list[dict[str, str]]:
    docs = docstring_index()
    rows = []
    for nodeid in pytest_nodeids():
        file_part, rest = nodeid.split("::", 1)
        func = rest.split("[", 1)[0].split("::")[-1]
        rows.append({
            "suite": file_part.split("/", 1)[0],
            "file": file_part,
            "test": rest,
            "doc": docs.get((file_part, func), ""),
            "area": area_for(nodeid),
        })
    return rows


# ----------------------------------------------------------- typescript ---
def typescript_rows() -> list[dict[str, str]]:
    if not (TS_DIR / "node_modules").exists():
        sys.exit("e2e-ts/node_modules is missing: run `npm ci` in e2e-ts/ first")
    proc = subprocess.run(
        ["npx", "playwright", "test", "--list", "--reporter=json"],
        cwd=TS_DIR, capture_output=True, text=True, check=True,
    )
    data = json.loads(proc.stdout)
    rows: list[dict[str, str]] = []

    def walk(suite: dict, spec_file: str, describes: list[str]) -> None:
        for spec in suite.get("specs", []):
            rows.append({"spec": spec_file, "describe": " › ".join(describes) or "—", "title": spec["title"]})
        for child in suite.get("suites", []):
            walk(child, spec_file, describes + [child["title"]])

    for file_suite in data["suites"]:
        walk(file_suite, file_suite["title"], [])
    return rows


# -------------------------------------------------------------- postman ---
def postman_rows() -> list[dict[str, object]]:
    collection = json.loads(POSTMAN.read_text(encoding="utf-8"))
    rows: list[dict[str, object]] = []

    def checks(item: dict) -> int:
        n = 0
        for event in item.get("event", []):
            if event.get("listen") == "test":
                n += sum(line.count("pm.test(") for line in event.get("script", {}).get("exec", []))
        return n

    def walk(items: list, folder: str) -> None:
        for item in items:
            if "item" in item:
                walk(item["item"], item["name"])
            else:
                rows.append({"folder": folder, "request": item["name"], "checks": checks(item)})

    walk(collection["item"], "—")
    return rows


# ------------------------------------------------------------- markdown ---
def cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render(py: list[dict[str, str]], ts: list[dict[str, str]], pm: list[dict[str, object]]) -> str:
    out: list[str] = []
    out.append("# Test inventory\n")
    out.append("Generated by `scripts/test_inventory.py` from the tests themselves — do not edit by hand; CI fails if this file is out of date. "
               "[TESTING.md](TESTING.md) explains what the tests are for; this is the complete list beside it.\n")

    # Summary
    per_suite = Counter(r["suite"] for r in py)
    per_file = Counter(r["file"] for r in py)
    total_py = len(py)
    total_checks = sum(int(r["checks"]) for r in pm)
    out.append("## Summary\n")
    out.append("| Suite | Runner | Tests |")
    out.append("| --- | --- | ---: |")
    out.append(f"| `tests/` (API) | pytest | {per_suite.get('tests', 0)} |")
    out.append(f"| `tests_ui/` (browser, Python Playwright) | pytest | {per_suite.get('tests_ui', 0)} |")
    out.append(f"| `e2e-ts/` (browser + API, TypeScript Playwright) | @playwright/test | {len(ts)} |")
    out.append(f"| `postman/` (API from the outside) | Newman | {len(pm)} requests, {total_checks} named checks |")
    out.append(f"| **Total** | | **{total_py + len(ts) + len(pm)} tests and requests** ({total_py} pytest, {len(ts)} Playwright TS, {len(pm)} Postman requests) |")
    out.append("")
    out.append("Per file (pytest counts parametrised cases individually, as the runner reports them):\n")
    out.append("| File | Tests |")
    out.append("| --- | ---: |")
    for f in sorted(per_file):
        out.append(f"| `{f}` | {per_file[f]} |")
    ts_files = Counter(r["spec"] for r in ts)
    for f in sorted(ts_files):
        out.append(f"| `e2e-ts/tests/{f}` | {ts_files[f]} |")
    out.append(f"| `postman/Radius.postman_collection.json` | {len(pm)} requests |")
    out.append("")

    # Python by area
    out.append("## Python suites, by area\n")
    by_area: dict[str, list[dict[str, str]]] = defaultdict(list)
    for r in py:
        by_area[r["area"]].append(r)
    for area, description in AREAS.items():
        rows = by_area.get(area, [])
        out.append(f"### {area} — {len(rows)}\n")
        out.append(f"{description}\n")
        if not rows:
            out.append("_No tests in this area._\n")
            continue
        out.append("| Suite | File | Test | What it checks |")
        out.append("| --- | --- | --- | --- |")
        for r in rows:
            out.append(f"| {r['suite']} | `{r['file']}` | `{cell(r['test'])}` | {cell(r['doc'])} |")
        out.append("")
    unknown = set(by_area) - set(AREAS)
    if unknown:
        sys.exit(f"tests placed in unlisted areas: {sorted(unknown)}")

    # TypeScript
    out.append("## TypeScript suite (`e2e-ts/`)\n")
    out.append("| Spec | Describe | Title |")
    out.append("| --- | --- | --- |")
    for r in ts:
        out.append(f"| `{r['spec']}` | {cell(r['describe'])} | {cell(r['title'])} |")
    out.append("")

    # Postman
    out.append("## Postman collection (`postman/`)\n")
    out.append("| Folder | Request | Named checks |")
    out.append("| --- | --- | ---: |")
    for r in pm:
        out.append(f"| {cell(str(r['folder']))} | {cell(str(r['request']))} | {r['checks']} |")
    out.append("")
    return "\n".join(out)


def main(argv: list[str]) -> int:
    check = "--check" in argv
    content = render(python_rows(), typescript_rows(), postman_rows())
    if check:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if current != content:
            sys.stderr.write("TEST_INVENTORY.md is out of date — run `python scripts/test_inventory.py` and commit the result.\n")
            return 1
        print("TEST_INVENTORY.md is up to date.")
        return 0
    OUTPUT.write_text(content, encoding="utf-8")
    print(f"wrote {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
