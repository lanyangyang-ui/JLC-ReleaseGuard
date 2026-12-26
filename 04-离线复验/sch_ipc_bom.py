"""Independent IPC-D-356A, BOM, CPL, FlyingProbe, and JLCEDA Pro V3 .esch2 parsers (pure stdlib)."""
from __future__ import annotations

import collections
import csv
import io
import json
import math
import pathlib
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from gerber_drill import decode_text, sha256_bytes


def canon_net(name: str) -> str:
    n = (name or "").strip().upper()
    if n in ("GND", "AGND", "DGND", "VSS", "0V"):
        return "GND"
    if n in ("3V3", "+3V3", "+3.3V", "3.3V", "VCC", "VDD", "VCC_3V3", "3V3_IN"):
        return "3V3"
    return n


def parse_ohms(text: str) -> Optional[float]:
    if not text:
        return None
    s = text.strip().replace("Ω", "").replace("ω", "").replace("ohm", "").replace("OHM", "").replace(" ", "")
    s = s.replace("±1%", "").replace("1%", "").strip()
    if not s:
        return None
    m = re.match(r"^(\d+)([RrKkMm])(\d+)$", s)
    if m:
        mult = {"R": 1.0, "K": 1e3, "M": 1e6}[m.group(2).upper()]
        return float(f"{m.group(1)}.{m.group(3)}") * mult
    m = re.match(r"^(\d+(?:\.\d+)?)([RrKkMm]?)(?:[^0-9A-Za-z].*)?$", s)
    if not m:
        m = re.search(r"(\d+(?:\.\d+)?)\s*([kKmMrR])(?![a-zA-Z])", text)
        if not m:
            return None
    val = float(m.group(1))
    mult = {"": 1.0, "R": 1.0, "K": 1e3, "M": 1e6}.get(m.group(2).upper(), 1.0)
    return val * mult


def parse_farads(text: str) -> Optional[float]:
    if not text:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*([pPnNuUμµmM])[fF]?", text.strip())
    if not m:
        return None
    mult = {
        "p": 1e-12, "P": 1e-12, "n": 1e-9, "N": 1e-9,
        "u": 1e-6, "U": 1e-6, "μ": 1e-6, "µ": 1e-6, "m": 1e-3, "M": 1e-3,
    }[m.group(2)]
    return float(m.group(1)) * mult


def parse_length_mm(text: Any) -> Optional[float]:
    if text is None:
        return None
    s = str(text).strip().strip('"').strip()
    if not s:
        return None
    low = s.lower()
    if low.endswith("mm"):
        return float(low[:-2].strip())
    if low.endswith("mil"):
        return float(low[:-3].strip()) * 0.0254
    if low.endswith("inch"):
        return float(low[:-4].strip()) * 25.4
    if low.endswith("in"):
        return float(low[:-2].strip()) * 25.4
    try:
        return float(s)
    except ValueError:
        return None


def parse_ipc356(text: str) -> Dict[str, Any]:
    unit_scale_mm = 0.00254
    unit_mode = "CUST 0 (0.1 mil)"
    aliases: Dict[str, str] = {}
    records: List[Dict[str, Any]] = []
    pin_nets: Dict[Tuple[str, str], str] = {}

    for raw_ln in text.splitlines():
        if not raw_ln.strip():
            continue
        if raw_ln.startswith("P  UNITS"):
            if "CUST 1" in raw_ln:
                unit_scale_mm, unit_mode = 0.001, "CUST 1 (0.001 mm)"
            elif "CUST 0" in raw_ln:
                unit_scale_mm, unit_mode = 0.00254, "CUST 0 (0.1 mil)"
            elif "CUST 2" in raw_ln:
                unit_scale_mm, unit_mode = 0.000254, "CUST 2 (0.01 mil)"
            continue
        if raw_ln.startswith("017"):
            parts = raw_ln[3:].strip().split(None, 1)
            if len(parts) == 2:
                aliases[parts[0].strip()] = parts[1].strip()
            continue
        code = raw_ln[:3]
        if code not in ("317", "327", "367"):
            continue
        ln = raw_ln.ljust(75)
        net_raw = ln[3:17].strip()
        net = aliases.get(net_raw, net_raw)
        refdes = ln[20:26].strip()
        pin_field = ln[26:32].strip()
        pin = pin_field[1:].strip() if pin_field.startswith("-") else pin_field
        drill_str = ln[32:37].strip()
        drill_mm = round(int(drill_str[1:]) * unit_scale_mm, 4) if (drill_str.startswith("D") and drill_str[1:].isdigit()) else None

        x_mm, y_mm = None, None
        m_xy = re.search(r"X([ +-]\d{6})Y([ +-]\d{6})", ln[40:])
        if m_xy:
            x_mm = round(int(m_xy.group(1).replace(" ", "")) * unit_scale_mm, 4)
            y_mm = round(int(m_xy.group(2).replace(" ", "")) * unit_scale_mm, 4)

        records.append({
            "code": code, "type": {"317": "THT", "327": "SMT", "367": "VIA"}[code],
            "net": net, "refdes": refdes, "pin": pin, "drill_mm": drill_mm, "x_mm": x_mm, "y_mm": y_mm,
        })
        if refdes and refdes.upper() != "VIA" and pin:
            pin_nets[(refdes, pin)] = net

    canon_pn = sorted((r, p, canon_net(n)) for (r, p), n in pin_nets.items())
    return {
        "unit_mode": unit_mode,
        "record_count": len(records),
        "component_count": len({r for r, _ in pin_nets}),
        "pin_count": len(pin_nets),
        "components": sorted({r for r, _ in pin_nets}),
        "nets": sorted(set(pin_nets.values())),
        "ipc_signature": sha256_bytes(json.dumps(canon_pn, separators=(",", ":")).encode()),
        "pin_nets": {f"{r}.{p}": n for (r, p), n in sorted(pin_nets.items())},
        "_pin_net_map": pin_nets,
        "_records": records,
    }


def _read_delimited_table(text: str) -> List[Dict[str, str]]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    delim = "\t" if lines[0].count("\t") >= lines[0].count(",") else ","
    reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delim)
    rows: List[Dict[str, str]] = []
    for row in reader:
        clean = {(k or "").strip().strip('"'): (v or "").strip().strip('"') for k, v in row.items() if k is not None}
        if any(clean.values()):
            rows.append(clean)
    return rows


def parse_bom(text: str) -> Dict[str, Any]:
    rows = _read_delimited_table(text)
    by_ref: Dict[str, Dict[str, Any]] = {}
    duplicates: List[str] = []

    def pick(row: Dict[str, str], *keys: str) -> str:
        low_map = {k.lower(): v for k, v in row.items()}
        for k in keys:
            if k.lower() in low_map and low_map[k.lower()]:
                return low_map[k.lower()]
        return ""

    for row in rows:
        des_str = pick(row, "Designator", "位号", "RefDes", "Reference")
        if not des_str:
            continue
        refs = [r.strip() for r in re.split(r"[,;\s]+", des_str) if r.strip()]
        val = pick(row, "Value", "值", "参数", "Comment", "型号", "Name")
        comment = pick(row, "Comment", "Value", "名称", "Name")
        fp = pick(row, "Footprint", "封装", "Package")
        mpn = pick(row, "Manufacturer Part", "制造商编号", "MPN", "Part Number")
        spn = pick(row, "Supplier Part", "立创编号", "LCSC", "LCSC Part", "供应商编号")
        for ref in refs:
            if ref in by_ref:
                duplicates.append(ref)
            by_ref[ref] = {
                "designator": ref, "value": val, "comment": comment, "footprint": fp,
                "mpn": mpn, "supplier_part": spn,
                "ohms": parse_ohms(val) or parse_ohms(comment),
                "farads": parse_farads(val) or parse_farads(comment),
            }

    canon_bom = sorted((r, d["value"], d["footprint"], d["mpn"], d["supplier_part"]) for r, d in by_ref.items())
    return {
        "row_count": len(rows), "component_count": len(by_ref),
        "designators": sorted(by_ref.keys()), "duplicates": duplicates,
        "bom_signature": sha256_bytes(json.dumps(canon_bom, separators=(",", ":")).encode()),
        "parts": by_ref,
    }


def parse_cpl(text: str) -> Dict[str, Any]:
    rows = _read_delimited_table(text)
    by_ref: Dict[str, Dict[str, Any]] = {}

    def pick(row: Dict[str, str], *keys: str) -> str:
        low_map = {k.lower(): v for k, v in row.items()}
        for k in keys:
            if k.lower() in low_map and low_map[k.lower()]:
                return low_map[k.lower()]
        return ""

    for row in rows:
        ref = pick(row, "Designator", "位号", "RefDes")
        if not ref:
            continue
        layer_raw = pick(row, "Layer", "层", "Side").upper()
        layer = "T" if layer_raw in ("T", "TOP", "顶层") else ("B" if layer_raw in ("B", "BOTTOM", "底层") else layer_raw)
        rot_str = pick(row, "Rotation", "角度", "Rot")
        try:
            rot = round(float(rot_str) % 360.0, 2) if rot_str != "" else None
        except ValueError:
            rot = None
        by_ref[ref] = {
            "designator": ref, "footprint": pick(row, "Footprint", "封装"),
            "mid_x_mm": parse_length_mm(pick(row, "Mid X", "Center-X(mm)", "X")),
            "mid_y_mm": parse_length_mm(pick(row, "Mid Y", "Center-Y(mm)", "Y")),
            "layer": layer, "rotation": rot, "smd": pick(row, "SMD"),
            "value": pick(row, "Value", "Comment"),
        }

    canon_cpl = sorted(
        (r, d["footprint"], d["layer"], round(d["mid_x_mm"] or 0.0, 3), round(d["mid_y_mm"] or 0.0, 3), d["rotation"])
        for r, d in by_ref.items()
    )
    return {
        "component_count": len(by_ref), "designators": sorted(by_ref.keys()),
        "cpl_signature": sha256_bytes(json.dumps(canon_cpl, separators=(",", ":")).encode()),
        "placements": by_ref,
    }


def extract_flying_probe_nets(fpt: Dict[str, Any]) -> Dict[Tuple[str, str], str]:
    pin_nets: Dict[Tuple[str, str], str] = {}
    pins = fpt.get("pins") if isinstance(fpt, dict) else None
    if not isinstance(pins, dict):
        return pin_nets
    fields, rows = pins.get("fields", []), pins.get("rows", [])
    if "PIN_NAME" not in fields or "NET_NAME" not in fields:
        return pin_nets
    i_n, i_net = fields.index("PIN_NAME"), fields.index("NET_NAME")
    for row in rows:
        if len(row) <= max(i_n, i_net):
            continue
        m = re.match(r"^([A-Za-z0-9_]+)[-.]([A-Za-z0-9_]+)$", str(row[i_n]))
        if m:
            pin_nets[(m.group(1), m.group(2))] = str(row[i_net])
    return pin_nets


class _UnionFind:
    def __init__(self) -> None:
        self.parent: Dict[str, str] = {}

    def find(self, x: str) -> str:
        if x not in self.parent:
            self.parent[x] = x
            return x
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _norm_y(val: float, y_dir: Optional[str]) -> float:
    return -val if (y_dir is None or y_dir == "down") else val


def _transform_pin(lx: float, ly: float, cx: float, cy: float, rot_deg: float, is_mirror: bool) -> Tuple[float, float]:
    px = -lx if is_mirror else lx
    py = ly
    rad = math.radians(rot_deg % 360.0)
    ca, sa = round(math.cos(rad), 12), round(math.sin(rad), 12)
    return (round(cx + px * ca - py * sa, 3), round(cy + px * sa + py * ca, 3))


def parse_esch2(path: pathlib.Path) -> Dict[str, Any]:
    text = decode_text(path.read_bytes())
    docs_meta: Dict[str, Dict[str, Any]] = {}
    deleted_docs: Set[str] = set()
    records: Dict[Tuple[str, str, str], Tuple[int, str, Optional[Dict[str, Any]]]] = {}
    cur_doc_uuid, cur_client = "", ""
    parse_errors = 0

    for ln in text.splitlines():
        if "||" not in ln:
            continue
        h_raw, b_raw = ln.split("||", 1)
        b_raw = b_raw.rstrip("|")
        try:
            head = json.loads(h_raw)
        except json.JSONDecodeError:
            parse_errors += 1
            continue
        rtype, rid, ticket = head.get("type", ""), str(head.get("id") or ""), int(head.get("ticket") or 0)
        if rtype == "DOCHEAD":
            try:
                obj = json.loads(b_raw)
            except json.JSONDecodeError:
                parse_errors += 1
                continue
            cur_doc_uuid = str(obj.get("uuid", ""))
            cur_client = str(obj.get("client", ""))
            docs_meta[cur_doc_uuid] = obj
            continue
        if rtype == "DELETE_DOC":
            deleted_docs.add(cur_doc_uuid)
            continue
        if b_raw in ("", '""'):
            obj = None
        else:
            try:
                obj = json.loads(b_raw)
            except json.JSONDecodeError:
                parse_errors += 1
                continue
        key = (cur_doc_uuid, rtype, rid)
        prev = records.get(key)
        if prev is None or ticket > prev[0] or (ticket == prev[0] and cur_client < prev[1]):
            records[key] = (ticket, cur_client, obj)

    by_doc: Dict[str, Dict[str, Dict[str, Dict[str, Any]]]] = collections.defaultdict(lambda: collections.defaultdict(dict))
    for (duuid, rtype, rid), (_, _, obj) in records.items():
        if duuid not in deleted_docs and obj is not None:
            by_doc[duuid][rtype][rid] = obj

    symbols: Dict[str, Dict[str, Any]] = {}
    devices: Dict[str, Dict[str, Any]] = {}
    sch_pages: List[str] = []

    for duuid, meta in docs_meta.items():
        if duuid in deleted_docs:
            continue
        dtype = meta.get("docType")
        if dtype == "SYMBOL":
            sr = by_doc[duuid]
            pins_raw = sr.get("PIN", {})
            pin_attrs: Dict[str, Dict[str, Any]] = collections.defaultdict(dict)
            sym_attrs: Dict[str, Any] = {}
            for a in sr.get("ATTR", {}).values():
                pid, k = a.get("parentId"), a.get("key")
                if pid in pins_raw and k:
                    pin_attrs[pid][k] = a.get("value")
                elif k and a.get("value") is not None:
                    sym_attrs[k] = a.get("value")
            pins = [{
                "id": pid, "partId": p.get("partId"),
                "x": float(p.get("x", 0)), "y": _norm_y(float(p.get("y", 0)), p.get("yAxisDirection")),
                "number": str(pin_attrs[pid].get("Pin Number") or pin_attrs[pid].get("Pin Name") or pid),
                "name": str(pin_attrs[pid].get("Pin Name") or ""),
            } for pid, p in pins_raw.items()]
            smeta = sr.get("META", {}).get("META", {})
            symbols[duuid] = {"title": smeta.get("title", ""), "docType": smeta.get("docType"), "pins": pins, "attrs": sym_attrs}
        elif dtype == "DEVICE":
            devices[duuid] = by_doc[duuid].get("META", {}).get("META", {})
        elif dtype == "SCH_PAGE":
            sch_pages.append(duuid)

    uf = _UnionFind()
    pt_nodes: Dict[Tuple[int, int], List[str]] = collections.defaultdict(list)
    net_label_nodes: Dict[str, List[str]] = collections.defaultdict(list)
    comp_records: List[Dict[str, Any]] = []
    pin_node_map: Dict[Tuple[str, str], str] = {}
    unsupported: Set[str] = set()

    def qpt(x: float, y: float) -> Tuple[int, int]:
        return (int(round(x * 10)), int(round(y * 10)))

    for page_uuid in sch_pages:
        precs = by_doc[page_uuid]
        for rtype in precs:
            if rtype in ("BUS", "BUS_ENTRY", "NET_PORT"):
                unsupported.add(f"sch_primitive:{rtype}")
        attrs_by_parent: Dict[str, Dict[str, Any]] = collections.defaultdict(dict)
        for a in precs.get("ATTR", {}).values():
            if a.get("parentId") and a.get("key"):
                attrs_by_parent[a["parentId"]][a["key"]] = a.get("value")

        wire_ids = set(precs.get("WIRE", {}).keys())
        lines_by_wire: Dict[str, List[Tuple[Tuple[float, float], Tuple[float, float]]]] = collections.defaultdict(list)
        for lobj in precs.get("LINE", {}).values():
            lg = lobj.get("lineGroup")
            if lg in wire_ids:
                yd = lobj.get("yAxisDirection")
                lines_by_wire[lg].append((
                    (float(lobj["startX"]), _norm_y(float(lobj["startY"]), yd)),
                    (float(lobj["endX"]), _norm_y(float(lobj["endY"]), yd)),
                ))

        for wid in wire_ids:
            wnode = f"W:{page_uuid}:{wid}"
            uf.find(wnode)
            w_net = attrs_by_parent.get(wid, {}).get("NET")
            if w_net:
                net_label_nodes[str(w_net).strip()].append(wnode)
            for p1, p2 in lines_by_wire.get(wid, []):
                pt_nodes[qpt(*p1)].append(wnode)
                pt_nodes[qpt(*p2)].append(wnode)

        for cid, cobj in precs.get("COMPONENT", {}).items():
            cattrs = dict(attrs_by_parent.get(cid, {}))
            emb = cobj.get("attrs") or {}
            sym_uuid = cattrs.get("Symbol") or ""
            dev_uuid = cattrs.get("Device") or ""
            if not dev_uuid and isinstance(emb.get("DeviceName"), str):
                try:
                    dev_uuid = json.loads(emb["DeviceName"]).get("uuid", "")
                except Exception:
                    pass
            sym = symbols.get(sym_uuid, {"title": "", "docType": None, "pins": [], "attrs": {}})
            dev = devices.get(dev_uuid, {})
            dev_attrs = dev.get("attributes") or {}

            def eff(*keys: str) -> str:
                for src in (cattrs, dev_attrs, sym.get("attrs", {})):
                    for k in keys:
                        if src.get(k) not in (None, ""):
                            return str(src[k])
                return ""

            designator = eff("Designator")
            global_net = eff("Global Net Name")
            part_id = cobj.get("partId")
            sym_pins = sym.get("pins", [])
            active_pins = [p for p in sym_pins if p.get("partId") == part_id] if (part_id and any(p.get("partId") == part_id for p in sym_pins)) else sym_pins
            if not active_pins:
                continue

            cx = float(cobj.get("x", 0))
            cy = _norm_y(float(cobj.get("y", 0)), cobj.get("yAxisDirection"))
            rot, mirror = float(cobj.get("rotation") or 0), bool(cobj.get("isMirror", False))

            is_netflag = bool(global_net) or (sym.get("docType") in (18, 19)) or (not designator and len(active_pins) == 1)
            if is_netflag:
                nname = global_net or sym.get("title") or eff("Name")
                for p in active_pins:
                    wx, wy = _transform_pin(p["x"], p["y"], cx, cy, rot, mirror)
                    fnode = f"F:{page_uuid}:{cid}:{p['id']}"
                    uf.find(fnode)
                    pt_nodes[qpt(wx, wy)].append(fnode)
                    if nname:
                        net_label_nodes[nname.strip()].append(fnode)
                continue

            for p in active_pins:
                wx, wy = _transform_pin(p["x"], p["y"], cx, cy, rot, mirror)
                pnode = f"P:{page_uuid}:{cid}:{p['number']}"
                uf.find(pnode)
                pt_nodes[qpt(wx, wy)].append(pnode)
                if designator:
                    pin_node_map[(designator, str(p["number"]))] = pnode

            comp_records.append({
                "id": cid, "designator": designator,
                "value": eff("Value", "Name") or dev.get("title", ""),
                "footprint": eff("Footprint"), "supplier_part": eff("Supplier Part"),
                "pin_count": len(active_pins),
            })

        # T-junctions on axis-aligned wires
        all_pts = list(pt_nodes.keys())
        for wid, segs in lines_by_wire.items():
            wnode = f"W:{page_uuid}:{wid}"
            for (x1, y1), (x2, y2) in segs:
                qx1, qy1, qx2, qy2 = *qpt(x1, y1), *qpt(x2, y2)
                if qx1 == qx2:
                    ymin, ymax = min(qy1, qy2), max(qy1, qy2)
                    for px, py in all_pts:
                        if px == qx1 and ymin <= py <= ymax:
                            pt_nodes[(px, py)].append(wnode)
                elif qy1 == qy2:
                    xmin, xmax = min(qx1, qx2), max(qx1, qx2)
                    for px, py in all_pts:
                        if py == qy1 and xmin <= px <= xmax:
                            pt_nodes[(px, py)].append(wnode)

    for nodes in pt_nodes.values():
        for other in nodes[1:]:
            uf.union(nodes[0], other)
    for nodes in net_label_nodes.values():
        for other in nodes[1:]:
            uf.union(nodes[0], other)

    root_names: Dict[str, Set[str]] = collections.defaultdict(set)
    for nname, nodes in net_label_nodes.items():
        for nd in nodes:
            root_names[uf.find(nd)].add(nname)

    net_conflicts: List[Dict[str, Any]] = []
    root_final: Dict[str, str] = {}
    auto_i = 1
    for root in sorted({uf.find(n) for n in pin_node_map.values()}):
        names = sorted(root_names.get(root, set()))
        if len(names) > 1 and len({canon_net(x) for x in names}) > 1:
            net_conflicts.append({"root": root, "conflicting_names": names})
        if names:
            root_final[root] = names[0]
        else:
            root_final[root] = f"NET_AUTO_{auto_i}"
            auto_i += 1

    pin_nets = {(r, p): root_final[uf.find(nd)] for (r, p), nd in sorted(pin_node_map.items())}
    ref_counts = collections.Counter(c["designator"] for c in comp_records if c["designator"])
    net_members: Dict[str, List[Tuple[str, str]]] = collections.defaultdict(list)
    for rp, nname in pin_nets.items():
        net_members[nname].append(rp)
    floating = [
        f"{r}.{p}" for nname, mem in sorted(net_members.items())
        if len(mem) == 1 and nname.startswith("NET_AUTO_") for r, p in mem
    ]

    return {
        "file": str(path), "page_count": len(sch_pages), "parse_errors": parse_errors,
        "component_count": len(comp_records), "designators": sorted(ref_counts.keys()),
        "duplicate_designators": sorted(r for r, c in ref_counts.items() if c > 1),
        "missing_designator_ids": [c["id"] for c in comp_records if not c["designator"]],
        "net_conflicts": net_conflicts, "floating_pins": floating,
        "unsupported": sorted(unsupported),
        "components": {c["designator"]: c for c in comp_records if c["designator"]},
        "pin_nets": {f"{r}.{p}": n for (r, p), n in sorted(pin_nets.items())},
        "_pin_net_map": pin_nets,
    }
