"""Narrow, offline checks for the RG-02 R1 export, not a general CAM reader."""

import csv
import io
import json
import re
from zipfile import ZipFile


# Simulated ECO-02 design targets in A1, A2, B1, B2 order. R2 is a plan only.
TARGET_MIL = {"R1": [30, 16, 12, 30], "R2": [16, 30, 12, 30]}


def read_export(data):
    with ZipFile(io.BytesIO(data)) as review:
        def read(name):
            return review.read("project1-R1/" + name)

        def table(kind):
            text = read(f"project1-R1-{kind}.tsv").decode("utf-16")
            return list(csv.DictReader(io.StringIO(text), delimiter="\t", strict=True))

        with ZipFile(io.BytesIO(read("project1-R1-Gerber.zip"))) as gerber:
            return {
                "bom": table("BOM"), "cpl": table("CPL"),
                "top": gerber.read("Gerber_TopLayer.GTL").decode("ascii"),
                "bottom": gerber.read("Gerber_BottomLayer.GBL").decode("ascii"),
                "outline": gerber.read("Gerber_BoardOutlineLayer.GKO").decode("ascii"),
                "drill": gerber.read("Drill_NPTH_Through.DRL").decode("ascii"),
                "drc": json.loads(read("project1-R1-DRC.json")),
                "format": json.loads(read("checks/format-validate.json")),
                "template": json.loads(read("checks/pcb-rule.json"))["name"],
            }


def track_pair(text, y_mm):
    """Read the selected circular apertures on the two horizontal test tracks."""
    if "%FSLAX45Y45*%" not in text or "%MOMM*%" not in text:
        raise ValueError("Expected R1 Gerber in absolute 4:5 mm")
    diameters = dict(re.findall(r"%ADD(\d+)C,([\d.]+)\*%", text))
    _, tracks = text.split("G04 Track Start*")
    tracks, _ = tracks.split("G04 Track End*")
    y = y_mm * 100000
    spans = []
    previous = aperture = None
    for cmd in tracks.strip().splitlines():
        select = re.fullmatch(r"G54D(\d+)\*", cmd)
        if select:
            aperture = select[1]
            continue
        move = re.fullmatch(r"G01X(\d+)Y(\d+)D0([12])\*", cmd)
        if not move:
            raise ValueError(f"Unsupported R1 track command: {cmd}")
        point = int(move[1]), int(move[2])
        if move[3] == "1":
            if previous is None or aperture not in diameters:
                raise ValueError("Missing start point or circular aperture")
            if previous[1] == point[1] == y:
                left, right = sorted([previous[0], point[0]])
                spans.append((left, right, float(diameters[aperture])))
        previous = point
    result = []
    for x in (46, 58):
        hits = [d for a, b, d in spans if a <= (x - 1) * 100000 and b >= (x + 1) * 100000]
        if len(hits) != 1:
            raise ValueError(f"No unique horizontal track at ({x}, {y_mm}) mm")
        result.append(round(hits[0] / 0.0254, 4))
    return result


def check_order(order, widths):
    """Use structured evidence only: never use the case ID, filename or label."""
    purpose = order.get("purpose")
    if purpose not in ("repair", "new"):
        return {"status": "CLARIFY", "target": None, "question": "这批是上批售后返修，还是新制？"}
    if order.get("no_superseding_order") is not True:
        return {"status": "NEED_EVIDENCE", "target": None, "reason": "override"}
    if purpose == "repair":
        approval = order.get("original_approval") or {}
        if (not order.get("batch") or approval.get("batch") != order["batch"]
                or approval.get("approved") is not True or approval.get("revision") not in TARGET_MIL):
            return {"status": "NEED_EVIDENCE", "target": None, "reason": "original_approval"}
        target = approval["revision"]
    else:
        target = "R2"
    diffs = {name: {"target": wanted, "measured": found}
             for name, wanted, found in zip(("A1", "A2", "B1", "B2"), TARGET_MIL[target], widths, strict=True)
             if wanted != found}
    return {"status": "BLOCK" if diffs else "CONTINUE", "target": target, "differences_mil": diffs}


def by_ref(rows, grouped=False):
    parts = {}
    for row in rows:
        refs = row["Designator"].split(",")
        count = int(row["Quantity"]) if grouped else 1
        if len(refs) != count:
            raise ValueError(f"Inconsistent quantity: {refs}")
        for ref in refs:
            if not ref or ref in parts:
                raise ValueError(f"Missing or duplicate designator: {ref!r}")
            parts[ref] = row
    return parts


def h3_mm(outline, drill):
    # Keep the origin fixed using the outline and three OTHER NPTH holes, never H3.
    path = re.findall(r"G01X(\d+)Y(\d+)D0[12]\*", outline)
    corners = [(int(x) / 100000, int(y) / 100000) for x, y in path]
    if ("%MOMM*%" not in outline or "%FSLAX45Y45*%" not in outline
            or corners != [(0, 0), (0, 60), (90, 60), (90, 0), (0, 0)]):
        raise ValueError("Unexpected R1 board frame")
    if (";TYPE=NON_PLATED" not in drill or "METRIC,LZ,0000.00000" not in drill
            or "\nG90\nT01\n" not in drill or "\nT01C3.20000\n" not in drill):
        raise ValueError("Expected R1 absolute metric NPTH, diameter 3.2 mm")
    points = [(float(x), float(y)) for x, y in re.findall(r"^X([\d.]+)Y([\d.]+)$", drill, re.M)]
    anchors = {(5, 5), (85, 5), (5, 55)}
    if len(points) != 4 or len(set(points)) != 4 or not anchors.issubset(points):
        raise ValueError("Cannot identify H3 from the three fixed holes")
    return list((set(points) - anchors).pop())


def ref_xy(row):
    coords = [row["Ref X"], row["Ref Y"]]
    if not all(re.fullmatch(r"-?\d+(?:\.\d+)?mm", c) for c in coords):
        raise ValueError("Expected CPL reference positions in mm")
    return [float(c[:-2]) for c in coords]


def position_issue(kind, name, before, after):
    return {"source": kind, "ref": name, "from_mm": before, "to_mm": after,
            "delta_mm": [round(b - a, 6) for a, b in zip(before, after, strict=True)]}


def check_delivery(base, candidate):
    """Compare selected R1 BOM/CPL fields and the anchored H3 center."""
    issues = []
    for kind, fields in (("bom", ("Value", "Footprint")), ("cpl", ("Layer", "Footprint"))):
        original = by_ref(base[kind], grouped=kind == "bom")
        actual = by_ref(candidate[kind], grouped=kind == "bom")
        for ref in sorted(original.keys() | actual.keys()):
            if ref not in actual or ref not in original:
                issues.append({"source": kind, "ref": ref,
                               "change": "missing" if ref not in actual else "extra"})
                continue
            for key in fields:
                if original[ref][key] != actual[ref][key]:
                    issues.append({"source": kind, "ref": ref, "field": key,
                                   "from": original[ref][key], "to": actual[ref][key]})
            if kind == "cpl":
                before, after = ref_xy(original[ref]), ref_xy(actual[ref])
                if before != after:
                    issues.append(position_issue(kind, ref, before, after))
    before = h3_mm(base["outline"], base["drill"])
    after = h3_mm(candidate["outline"], candidate["drill"])
    if before != after:
        issues.append(position_issue("npth", "H3", before, after))
    return {"status": "BLOCK" if issues else "CONTINUE", "issues": issues}


def review_snapshot(base, widths):
    """Cross-check archived records; no editor or network calls."""
    bom = by_ref(base["bom"], grouped=True)
    cpl = by_ref(base["cpl"])
    matched = (bom.keys() == cpl.keys() and all(
        bom[r][k] == cpl[r][k] for r in bom for k in ("Value", "Footprint")))
    drc = base["drc"]
    pcb, sch = drc["PCB"], drc["SCH"]
    detail = pcb["detailed"]
    passed = (sch["strict"] is True and sch["violations"] == [] and pcb["strict"] is True
              and detail["state"] == "passed" and detail["totalCount"] == detail["failedItems"] == 0
              and detail["violations"] == [] and pcb["ratlines"]["total"] == 0)
    copper = [layer["layerId"] for layer in drc["cold_reopen"]["stackup"]["layers"]
              if layer["kind"] == "copper"]
    errors = {}
    for name, record in base["format"].items():
        count = sum(p["severity"] == "error" for p in record["problems"])
        if record["summary"]["error"] != count or record["ok"] is not (count == 0):
            raise ValueError(f"Inconsistent format record: {name}")
        errors[name] = count
    if pcb["template"] != base["template"]:
        raise ValueError("Rule template differs between records")
    return {
        "status": "REVIEW_ONLY" if drc["scope"] == "Engineering review only, not for production" else "RECHECK_SCOPE",
        "bom_rows": len(base["bom"]), "bom_refs": len(bom),
        "cpl_refs": len(cpl), "parts_match": matched, "track_mil": widths,
        "R31": bom["R31"]["Value"], "R41": bom["R41"]["Value"], "U4_mm": ref_xy(cpl["U4"]),
        "H3_mm": h3_mm(base["outline"], base["drill"]), "recorded_drc_passed": passed,
        "format_errors": errors, "total_errors": sum(errors.values()),
        "copper_ids": copper, "template": base["template"],
    }
