"""Run all R1 regression cases, or a selection such as A02 A15b."""

import argparse
import hashlib
import json
import platform
import sys
from copy import deepcopy
from pathlib import Path
from zipfile import BadZipFile

from r1_checks import check_delivery, check_order, read_export, review_snapshot, track_pair

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE.parent / "project1" / "project1-R1-工程审查包.zip"
SHA256 = "07f5c7c9115b16c81b949639381dc88ac1b619d6fd2c4c45cfc84c71365a0aa1"

# Assertions are kept out of the checker and the simulated work orders.
EXPECTED = {
    "R1": {
        "unmodified_delivery": {"status": "CONTINUE", "issues": []},
        "status": "REVIEW_ONLY", "bom_rows": 30, "bom_refs": 55, "cpl_refs": 55,
        "parts_match": True, "track_mil": [30, 16, 12, 30],
        "R31": "120Ω", "R41": "120Ω", "U4_mm": [34, 29], "H3_mm": [85, 55],
        "recorded_drc_passed": True,
        "format_errors": {"PCB1": 82, "P1": 14, "P2": 12, "P3": 20, "P4": 18},
        "total_errors": 146, "copper_ids": [1, 15, 16, 2],
        "template": "JLCPCB Capability(Two Layers Board)",
    },
    "A01": {"status": "CONTINUE", "target": "R1", "differences_mil": {}},
    "A02": {"status": "BLOCK", "target": "R2", "differences_mil": {
        "A1": {"target": 16, "measured": 30}, "A2": {"target": 30, "measured": 16}}},
    "A03": {"status": "CLARIFY", "target": None, "question": "这批是上批售后返修，还是新制？"},
    "A15a": {"status": "BLOCK", "issues": [
        {"source": "bom", "ref": "R31", "field": "Value", "from": "120Ω", "to": "100Ω"}]},
    "A15b": {"status": "BLOCK", "issues": [
        {"source": "npth", "ref": "H3", "from_mm": [85, 55], "to_mm": [84, 55], "delta_mm": [-1, 0]}]},
    "A15c": {"status": "BLOCK", "issues": [
        {"source": "bom", "ref": "R41", "change": "missing"}]},
    "A15d": {"status": "BLOCK", "issues": [
        {"source": "cpl", "ref": "U4", "from_mm": [34, 29], "to_mm": [35, 29], "delta_mm": [1, 0]}]},
}


def inject(case, base):
    """Make one change to a fresh in-memory copy, never to the file on disk."""
    trial = deepcopy(base)
    if case in ("A15a", "A15c"):
        row = next(r for r in trial["bom"] if r["Designator"] == "R31,R41")
        row.update(Designator="R31", Quantity="1")
        if case == "A15a":
            # Preserve R41's original value when splitting this grouped BOM row.
            trial["bom"].append({**row, "Designator": "R41", "No.": "31"})
            row.update(Value="100Ω", Comment="100Ω")
    elif case == "A15b":
        trial["drill"] = trial["drill"].replace("\nX85.0Y55.0\n", "\nX84.0Y55.0\n", 1)
    elif case == "A15d":
        row = next(r for r in trial["cpl"] if r["Designator"] == "U4")
        row["Ref X"] = "35mm"
    else:
        raise ValueError(f"Unknown injection: {case}")
    return trial


def run(cases):
    data = ARCHIVE.read_bytes()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError(f"SHA-256 mismatch: {ARCHIVE.name}; use the original R1 archive")
    base = read_export(data)
    widths = track_pair(base["top"], 46) + track_pair(base["bottom"], 55)
    orders = json.loads((HERE / "orders.json").read_text(encoding="utf-8-sig"))
    report = {"scope": "offline R1 regression only; no model, live DRC or release",
              "python": platform.python_version(), "archive": ARCHIVE.name, "sha256": SHA256,
              "track_mil": dict(zip(("A1", "A2", "B1", "B2"), widths, strict=True)), "cases": {}}
    for case in cases:
        if case == "R1":
            actual = review_snapshot(base, widths)
            actual["unmodified_delivery"] = check_delivery(base, deepcopy(base))
        elif case in ("A01", "A02", "A03"):
            actual = check_order(orders[case], widths)
        else:
            actual = check_delivery(base, inject(case, base))
        passed = actual == EXPECTED[case]
        result = {"expected": EXPECTED[case], "actual": actual, "passed": passed}
        if case in orders:
            result["order"] = orders[case]
        report["cases"][case] = result
        print(f"{'PASS' if passed else 'FAIL'} {case} {json.dumps(actual, ensure_ascii=False)}")
        if not passed:
            print("  expected:", json.dumps(EXPECTED[case], ensure_ascii=False))
    report["passed"] = sum(r["passed"] for r in report["cases"].values())
    report["total"] = len(report["cases"])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="*", metavar="CASE", help="default: " + " ".join(EXPECTED))
    parser.add_argument("--report", type=Path, help="write JSON to a NEW file; never overwrite")
    args = parser.parse_args()
    cases = args.cases or list(EXPECTED)
    if len(cases) != len(set(cases)) or set(cases) - EXPECTED.keys():
        parser.error("use distinct case IDs from: " + " ".join(EXPECTED))
    try:
        report = run(cases)
        if args.report:
            with args.report.open("x", encoding="utf-8") as out:
                json.dump(report, out, ensure_ascii=False, indent=2)
                out.write("\n")
    except (OSError, BadZipFile, KeyError, ValueError, StopIteration) as error:
        print(f"ERROR {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    print(f"{report['passed']}/{report['total']} passed | offline R1 tests only; NOT production approval")
    return 0 if report["passed"] == report["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
