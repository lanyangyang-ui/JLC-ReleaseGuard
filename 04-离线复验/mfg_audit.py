#!/usr/bin/env python3
"""Independent manufacturing-package & schematic auditor CLI for TraceKey / JLC-ReleaseGuard.

Pure Python standard library only. Does NOT call lceda-pro and is NOT JLCEDA native DRC.
Subcommands:
  gerber <zip|dir>         Audit RS-274X copper tracks (0 arcs, H/V/45 deg) & Excellon drills
  sch <file.esch2>         Audit JLCEDA Pro V3 schematic connectivity & TraceKey topology
  pack --gerber ...        Cross-audit Gerber + IPC-D-356A + BOM + CPL + Schematic
  diff --gerber-a ...      Compare two packs & classify ReleaseGuard diff category
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

# Ensure sibling modules resolve when invoked from any CWD
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from gerber_drill import audit_gerber_package, decode_text  # noqa: E402
from sch_ipc_bom import (  # noqa: E402
    canon_net,
    extract_flying_probe_nets,
    parse_bom,
    parse_cpl,
    parse_esch2,
    parse_ipc356,
)

TRACEKEY_EXPECTED_REFS = {"J1", "R1", "R2", "R3", "R4", "R5", "R6", "C1", "C2", "D1"}
TRACEKEY_J1_EXPECTED = {
    "1": "GND",
    "2": "3V3",
    "3": "ID2",
    "4": "ID1",
    "5": "ID0",
    "6": "SKU",
    "7": "3V3",
    "8": "GND",
}


def verify_tracekey_spec(
    pin_nets: Dict[Tuple[str, str], str],
    bom_parts: Optional[Dict[str, Dict[str, Any]]] = None,
    expect_variant: Optional[str] = None,
) -> Dict[str, Any]:
    issues: List[str] = []
    warnings: List[str] = []

    present_refs = {r for r, _ in pin_nets}
    missing_refs = sorted(TRACEKEY_EXPECTED_REFS - present_refs)
    extra_refs = sorted(present_refs - TRACEKEY_EXPECTED_REFS)
    if missing_refs:
        issues.append(f"Missing expected TraceKey components: {missing_refs}")
    if extra_refs:
        warnings.append(f"Extra components beyond core TraceKey 10-part set: {extra_refs}")

    def pnet(ref: str, pin: str) -> str:
        return canon_net(pin_nets.get((ref, pin), ""))

    def comp_nets(ref: str) -> Dict[str, str]:
        return {p: canon_net(n) for (r, p), n in pin_nets.items() if r == ref}

    # 1. Symmetric J1 8-pin pinout
    j1_actual = {str(i): pnet("J1", str(i)) for i in range(1, 9)}
    for pin, exp in TRACEKEY_J1_EXPECTED.items():
        act = j1_actual.get(pin, "")
        if act != exp:
            issues.append(f"J1.{pin} expected net '{exp}', got '{act or '<MISSING>'}'")

    # 2. Copper-encoded ID2..ID0 via 1k strap resistors
    id_bits: Dict[str, Optional[int]] = {}
    id_resistors: Dict[str, Optional[str]] = {}
    for id_net in ("ID2", "ID1", "ID0"):
        attached = []
        for r in sorted(present_refs):
            if not r.startswith("R"):
                continue
            vals = list(comp_nets(r).values())
            if len(vals) == 2 and id_net in vals:
                other = vals[1] if vals[0] == id_net else vals[0]
                attached.append((r, other))
        if len(attached) != 1:
            issues.append(f"Net {id_net} expected 1 strap resistor, found {attached}")
            id_bits[id_net], id_resistors[id_net] = None, None
        else:
            rname, other_net = attached[0]
            id_resistors[id_net] = rname
            if other_net == "3V3":
                id_bits[id_net] = 1
            elif other_net == "GND":
                id_bits[id_net] = 0
            else:
                issues.append(f"Strap resistor {rname} on {id_net} connects to '{other_net}' instead of 3V3/GND")
                id_bits[id_net] = None

    code_str = (
        f"{id_bits['ID2']}{id_bits['ID1']}{id_bits['ID0']}"
        if all(id_bits[k] is not None for k in ("ID2", "ID1", "ID0"))
        else "UNKNOWN"
    )
    copper_version = {"101": "A", "011": "B"}.get(code_str, "UNKNOWN")
    if copper_version == "UNKNOWN":
        issues.append(f"Copper ID2..ID0 code '{code_str}' matches neither A (101) nor B (011)")

    # 3. SKU divider (R4 upper, R5 lower, C2 filter) & C1 power decoupling
    if set(comp_nets("R4").values()) != {"3V3", "SKU"}:
        issues.append(f"R4 expected nets {{3V3, SKU}}, got {sorted(set(comp_nets('R4').values()))}")
    if set(comp_nets("R5").values()) != {"SKU", "GND"}:
        issues.append(f"R5 expected nets {{SKU, GND}}, got {sorted(set(comp_nets('R5').values()))}")
    if set(comp_nets("C2").values()) != {"SKU", "GND"}:
        issues.append(f"C2 expected nets {{SKU, GND}}, got {sorted(set(comp_nets('C2').values()))}")
    if set(comp_nets("C1").values()) != {"3V3", "GND"}:
        issues.append(f"C1 expected nets {{3V3, GND}}, got {sorted(set(comp_nets('C1').values()))}")

    # 4. D1 (pad 1=K cathode, pad 2=A anode) + R6 series polarity
    d1_k, d1_a = pnet("D1", "1"), pnet("D1", "2")
    r6_nets = set(comp_nets("R6").values())
    led_ok = (
        (d1_k == "GND" and d1_a not in ("", "GND", "3V3") and r6_nets == {"3V3", d1_a})
        or (d1_a == "3V3" and d1_k not in ("", "3V3", "GND") and r6_nets == {d1_k, "GND"})
    )
    if not led_ok:
        if (d1_a == "GND" and r6_nets == {"3V3", d1_k}) or (d1_k == "3V3" and r6_nets == {d1_a, "GND"}):
            issues.append(
                f"D1 LED POLARITY REVERSED (spec pad 1=K toward GND, pad 2=A toward 3V3; "
                f"got D1.1={d1_k}, D1.2={d1_a}, R6={sorted(r6_nets)})"
            )
        else:
            issues.append(f"D1/R6 indicator branch invalid: D1.1(K)={d1_k}, D1.2(A)={d1_a}, R6={sorted(r6_nets)}")

    # 5. BOM resistance/capacitance values & assembly SKU
    assembly_sku = "UNKNOWN"
    if bom_parts:
        for rname in ("R1", "R2", "R3", "R6"):
            part = bom_parts.get(rname)
            if not part:
                issues.append(f"BOM missing {rname}")
            elif part["ohms"] is None or abs(part["ohms"] - 1000.0) > 15.0:
                issues.append(f"BOM {rname} expected 1k ohm, got '{part['value']}' ({part['ohms']})")
        r4 = bom_parts.get("R4")
        if not r4:
            issues.append("BOM missing R4")
        elif r4["ohms"] is None or abs(r4["ohms"] - 10000.0) > 150.0:
            issues.append(f"BOM R4 expected 10k ohm, got '{r4['value']}' ({r4['ohms']})")
        r5 = bom_parts.get("R5")
        if not r5:
            issues.append("BOM missing R5")
        elif r5["ohms"] is not None:
            if abs(r5["ohms"] - 3300.0) <= 1.0:
                assembly_sku = "S"
            elif abs(r5["ohms"] - 15000.0) <= 1.0:
                assembly_sku = "L"
            else:
                issues.append(f"BOM R5 expected 3.30k (S) or 15.0k (L), got '{r5['value']}' ({r5['ohms']} ohm)")
        else:
            issues.append(f"BOM R5 value unparseable: '{r5['value']}'")
        for cname in ("C1", "C2"):
            part = bom_parts.get(cname)
            if not part:
                issues.append(f"BOM missing {cname}")
            elif part["farads"] is None or abs(part["farads"] - 100e-9) > 1e-9:
                issues.append(f"BOM {cname} expected 100nF, got '{part['value']}'")

    detected_variant = (
        f"{copper_version}-{assembly_sku}"
        if assembly_sku != "UNKNOWN"
        else copper_version
    )
    if expect_variant:
        exp = expect_variant.strip().upper()
        if "-" in exp and detected_variant != exp:
            issues.append(f"Expected variant {exp}, detected {detected_variant}")
        elif "-" not in exp and copper_version != exp:
            issues.append(f"Expected copper version {exp}, detected {copper_version}")

    return {
        "pass": len(issues) == 0,
        "issues": issues,
        "warnings": warnings,
        "id_code_binary": code_str,
        "id_resistors": id_resistors,
        "copper_version": copper_version,
        "assembly_sku": assembly_sku,
        "detected_variant": detected_variant,
        "j1_pinout": j1_actual,
    }


def audit_pack(
    gerber_path: Optional[pathlib.Path] = None,
    ipc_path: Optional[pathlib.Path] = None,
    bom_path: Optional[pathlib.Path] = None,
    cpl_path: Optional[pathlib.Path] = None,
    sch_path: Optional[pathlib.Path] = None,
    expect_variant: Optional[str] = None,
    tracekey_mode: bool = True,
    angle_tol_deg: float = 0.5,
) -> Dict[str, Any]:
    issues: List[str] = []
    warnings: List[str] = []
    result: Dict[str, Any] = {}

    gerber_res = audit_gerber_package(gerber_path, angle_tol_deg=angle_tol_deg, check_j1_drill=tracekey_mode) if gerber_path else None
    ipc_res = parse_ipc356(decode_text(ipc_path.read_bytes())) if ipc_path else None
    bom_res = parse_bom(decode_text(bom_path.read_bytes())) if bom_path else None
    cpl_res = parse_cpl(decode_text(cpl_path.read_bytes())) if cpl_path else None
    sch_res = parse_esch2(sch_path) if sch_path else None

    if gerber_res:
        result["gerber"] = {k: v for k, v in gerber_res.items() if not k.startswith("_")}
        if not gerber_res["pass"]:
            issues.extend([f"[Gerber] {x}" for x in gerber_res["issues"]])
        warnings.extend([f"[Gerber] {x}" for x in gerber_res["warnings"]])
    if ipc_res:
        result["ipc"] = {k: v for k, v in ipc_res.items() if not k.startswith("_")}
    if bom_res:
        result["bom"] = bom_res
        if bom_res["duplicates"]:
            issues.append(f"[BOM] Duplicate designators: {bom_res['duplicates']}")
    if cpl_res:
        result["cpl"] = cpl_res
    if sch_res:
        result["sch"] = {k: v for k, v in sch_res.items() if not k.startswith("_")}
        if sch_res["duplicate_designators"]:
            issues.append(f"[SCH] Duplicate designators: {sch_res['duplicate_designators']}")
        if sch_res["net_conflicts"]:
            issues.append(f"[SCH] Net name conflicts: {sch_res['net_conflicts']}")
        if sch_res["floating_pins"]:
            issues.append(f"[SCH] Floating pins: {sch_res['floating_pins']}")

    # Cross-file designator set comparison
    ref_sets: Dict[str, Set[str]] = {}
    if bom_res:
        ref_sets["BOM"] = set(bom_res["designators"])
    if cpl_res:
        ref_sets["CPL"] = set(cpl_res["designators"])
    if ipc_res:
        ref_sets["IPC"] = set(ipc_res["components"])
    if sch_res:
        ref_sets["SCH"] = set(sch_res["designators"])

    if len(ref_sets) >= 2:
        names = sorted(ref_sets.keys())
        base = ref_sets[names[0]]
        for other in names[1:]:
            if ref_sets[other] != base:
                issues.append(
                    f"[Cross-Ref] Designator mismatch {names[0]} vs {other}: "
                    f"only_{names[0]}={sorted(base - ref_sets[other])}, only_{other}={sorted(ref_sets[other] - base)}"
                )

    # Cross-file pin-net comparison
    net_sources: Dict[str, Dict[Tuple[str, str], str]] = {}
    if ipc_res and ipc_res["_pin_net_map"]:
        net_sources["IPC"] = ipc_res["_pin_net_map"]
    if sch_res and sch_res["_pin_net_map"]:
        net_sources["SCH"] = sch_res["_pin_net_map"]
    if gerber_res and gerber_res.get("_flying_probe") and "parse_error" not in gerber_res["_flying_probe"]:
        fp_nets = extract_flying_probe_nets(gerber_res["_flying_probe"])
        if fp_nets:
            net_sources["FlyingProbe"] = fp_nets

    if len(net_sources) >= 2:
        snames = sorted(net_sources.keys())
        bname, bmap = snames[0], net_sources[snames[0]]
        for oname in snames[1:]:
            omap = net_sources[oname]
            diffs = []
            for k in sorted(set(bmap) | set(omap)):
                na, nb = canon_net(bmap.get(k, "")), canon_net(omap.get(k, ""))
                if na != nb and not (na.startswith(("NET_AUTO_", "$", "N$")) and nb.startswith(("NET_AUTO_", "$", "N$"))):
                    diffs.append({"pin": f"{k[0]}.{k[1]}", bname: bmap.get(k), oname: omap.get(k)})
            if diffs:
                issues.append(f"[Cross-Net] {bname} vs {oname} mismatch ({len(diffs)} pin(s)): {diffs[:8]}")

    primary_nets = net_sources.get("IPC") or net_sources.get("SCH") or net_sources.get("FlyingProbe")
    if tracekey_mode and primary_nets:
        tk = verify_tracekey_spec(
            primary_nets,
            bom_parts=bom_res["parts"] if bom_res else None,
            expect_variant=expect_variant,
        )
        result["tracekey"] = tk
        if not tk["pass"]:
            issues.extend([f"[TraceKey] {x}" for x in tk["issues"]])
        warnings.extend([f"[TraceKey] {x}" for x in tk["warnings"]])

    result["pass"] = len(issues) == 0
    result["issues"] = issues
    result["warnings"] = warnings
    result["_raw"] = {"gerber": gerber_res, "ipc": ipc_res, "bom": bom_res, "cpl": cpl_res, "sch": sch_res}
    return result


def diff_packs(pack_a: Dict[str, Any], pack_b: Dict[str, Any]) -> Dict[str, Any]:
    ra, rb = pack_a["_raw"], pack_b["_raw"]
    missing_evidence = ["gerber"] if not (ra["gerber"] and rb["gerber"]) else []

    raw_file_diffs: List[str] = []
    copper_changed_layers: List[Dict[str, Any]] = []
    drill_changed = False
    missing_track_defect = False

    if ra["gerber"] and rb["gerber"]:
        ga, gb = ra["gerber"], rb["gerber"]
        for fn in sorted(set(ga["file_sha256"]) | set(gb["file_sha256"])):
            if ga["file_sha256"].get(fn) != gb["file_sha256"].get(fn):
                raw_file_diffs.append(fn)

        def by_role(g: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
            return {v["layer_role"]: v for v in g["_raw_layers"].values() if v["layer_role"].startswith("copper_")}

        ca, cb = by_role(ga), by_role(gb)
        for role in sorted(set(ca) | set(cb)):
            la, lb = ca.get(role), cb.get(role)
            if not la or not lb:
                copper_changed_layers.append({"role": role, "reason": "layer_missing_in_one_pack"})
                continue
            if la["geom_signature"] != lb["geom_signature"]:
                copper_changed_layers.append({
                    "role": role,
                    "a_tracks": la["track_segment_count"], "b_tracks": lb["track_segment_count"],
                    "track_delta": lb["track_segment_count"] - la["track_segment_count"],
                    "a_len_mm": la["track_total_length_mm"], "b_len_mm": lb["track_total_length_mm"],
                    "a_object_configs": la["object_configs"], "b_object_configs": lb["object_configs"],
                })
                if (la["track_segment_count"] > 0 and lb["track_segment_count"] == 0) or (
                    lb["track_segment_count"] > 0 and la["track_segment_count"] == 0
                ):
                    missing_track_defect = True
        drill_changed = ga["summary"]["drill_functional_signature"] != gb["summary"]["drill_functional_signature"]

    ipc_diffs = []
    if ra["ipc"] and rb["ipc"]:
        ma, mb = ra["ipc"]["_pin_net_map"], rb["ipc"]["_pin_net_map"]
        for k in sorted(set(ma) | set(mb)):
            if canon_net(ma.get(k, "")) != canon_net(mb.get(k, "")):
                ipc_diffs.append({"pin": f"{k[0]}.{k[1]}", "a_net": ma.get(k), "b_net": mb.get(k)})

    bom_diffs = []
    if ra["bom"] and rb["bom"]:
        pa, pb = ra["bom"]["parts"], rb["bom"]["parts"]
        for ref in sorted(set(pa) | set(pb)):
            da, db = pa.get(ref), pb.get(ref)
            if not da or not db:
                bom_diffs.append({"designator": ref, "a": da, "b": db})
            elif (da["value"], da["footprint"], da["mpn"], da["supplier_part"]) != (
                db["value"], db["footprint"], db["mpn"], db["supplier_part"]
            ):
                bom_diffs.append({
                    "designator": ref, "a_value": da["value"], "b_value": db["value"],
                    "a_mpn": da["mpn"], "b_mpn": db["mpn"], "a_spn": da["supplier_part"], "b_spn": db["supplier_part"],
                })

    cpl_diffs = []
    if ra["cpl"] and rb["cpl"]:
        pa, pb = ra["cpl"]["placements"], rb["cpl"]["placements"]
        for ref in sorted(set(pa) | set(pb)):
            da, db = pa.get(ref), pb.get(ref)
            if not da or not db:
                cpl_diffs.append({"designator": ref, "a": da, "b": db})
            elif (
                abs((da["mid_x_mm"] or 0.0) - (db["mid_x_mm"] or 0.0)) > 0.02
                or abs((da["mid_y_mm"] or 0.0) - (db["mid_y_mm"] or 0.0)) > 0.02
                or da["layer"] != db["layer"]
                or da["rotation"] != db["rotation"]
            ):
                cpl_diffs.append({"designator": ref, "a": da, "b": db})

    copper_changed = bool(copper_changed_layers) or bool(ipc_diffs) or drill_changed
    assembly_changed = bool(bom_diffs) or bool(cpl_diffs)

    if missing_evidence:
        cls = "INCOMPLETE_EVIDENCE"
    elif missing_track_defect:
        cls = "EXPORT_DEFECT_MISSING_TRACKS"
    elif not copper_changed and not assembly_changed:
        cls = "EQUIVALENT_REEXPORT"
    elif copper_changed and not assembly_changed:
        cls = "COPPER_ONLY_CHANGE"
    elif assembly_changed and not copper_changed:
        cls = "ASSEMBLY_ONLY_CHANGE"
    else:
        cls = "LAYER_OR_MIXED_CHANGE"

    return {
        "classification": cls,
        "raw_file_hash_diff_count": len(raw_file_diffs),
        "raw_file_hash_diffs": raw_file_diffs,
        "copper_changed": copper_changed,
        "drill_changed": drill_changed,
        "assembly_changed": assembly_changed,
        "copper_layer_diffs": copper_changed_layers,
        "ipc_net_diffs": ipc_diffs,
        "bom_diffs": bom_diffs,
        "cpl_diffs": cpl_diffs,
        "pack_a_variant": pack_a.get("tracekey", {}).get("detected_variant"),
        "pack_b_variant": pack_b.get("tracekey", {}).get("detected_variant"),
        "missing_evidence": missing_evidence,
    }


def _strip_private(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_private(v) for k, v in obj.items() if not k.startswith("_")}
    if isinstance(obj, list):
        return [_strip_private(x) for x in obj]
    return obj


def _emit(data: Dict[str, Any], json_out: Optional[str]) -> None:
    text = json.dumps(_strip_private(data), ensure_ascii=False, indent=2)
    if json_out:
        pathlib.Path(json_out).write_text(text + "\n", encoding="utf-8")
    print(text)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Independent Gerber/Drill/SCH/IPC/BOM/CPL auditor (NOT native DRC).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_g = sub.add_parser("gerber")
    p_g.add_argument("path", type=pathlib.Path)
    p_g.add_argument("--angle-tol", type=float, default=0.5)
    p_g.add_argument("--no-j1-drill", action="store_true")
    p_g.add_argument("--json-out")

    p_s = sub.add_parser("sch")
    p_s.add_argument("path", type=pathlib.Path)
    p_s.add_argument("--expect-variant")
    p_s.add_argument("--no-tracekey", action="store_true")
    p_s.add_argument("--json-out")

    p_p = sub.add_parser("pack")
    p_p.add_argument("--gerber", type=pathlib.Path)
    p_p.add_argument("--ipc", type=pathlib.Path)
    p_p.add_argument("--bom", type=pathlib.Path)
    p_p.add_argument("--cpl", type=pathlib.Path)
    p_p.add_argument("--sch", type=pathlib.Path)
    p_p.add_argument("--expect-variant")
    p_p.add_argument("--no-tracekey", action="store_true")
    p_p.add_argument("--angle-tol", type=float, default=0.5)
    p_p.add_argument("--json-out")

    p_d = sub.add_parser("diff")
    for side in ("a", "b"):
        p_d.add_argument(f"--gerber-{side}", type=pathlib.Path)
        p_d.add_argument(f"--ipc-{side}", type=pathlib.Path)
        p_d.add_argument(f"--bom-{side}", type=pathlib.Path)
        p_d.add_argument(f"--cpl-{side}", type=pathlib.Path)
    p_d.add_argument("--no-tracekey", action="store_true")
    p_d.add_argument("--json-out")

    args = ap.parse_args(argv)
    if args.cmd == "gerber":
        res = audit_gerber_package(args.path, angle_tol_deg=args.angle_tol, check_j1_drill=not args.no_j1_drill)
        _emit(res, args.json_out)
        return 0 if res["pass"] else 1
    if args.cmd == "sch":
        res = audit_pack(sch_path=args.path, expect_variant=args.expect_variant, tracekey_mode=not args.no_tracekey)
        _emit(res, args.json_out)
        return 0 if res["pass"] else 1
    if args.cmd == "pack":
        res = audit_pack(
            gerber_path=args.gerber, ipc_path=args.ipc, bom_path=args.bom,
            cpl_path=args.cpl, sch_path=args.sch, expect_variant=args.expect_variant,
            tracekey_mode=not args.no_tracekey, angle_tol_deg=args.angle_tol,
        )
        _emit(res, args.json_out)
        return 0 if res["pass"] else 1
    if args.cmd == "diff":
        pa = audit_pack(gerber_path=args.gerber_a, ipc_path=args.ipc_a, bom_path=args.bom_a, cpl_path=args.cpl_a, tracekey_mode=not args.no_tracekey)
        pb = audit_pack(gerber_path=args.gerber_b, ipc_path=args.ipc_b, bom_path=args.bom_b, cpl_path=args.cpl_b, tracekey_mode=not args.no_tracekey)
        _emit(diff_packs(pa, pb), args.json_out)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
