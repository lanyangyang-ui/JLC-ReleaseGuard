#!/usr/bin/env python3
"""TraceKey 四版本工程家族独立核查脚本（纯 Python 标准库）。

用法:
    python verify_family.py <工程家族根目录> [--json-out <输出JSON路径>]

核查内容:
- 从根目录递归查找 TraceKey-A-S.eprj3、TraceKey-A-L.eprj3、
  TraceKey-B-S.eprj3、TraceKey-B-L.eprj3，并定位各自子目录下的
  pcb/PCB1.epcb2 与 sch/Schematic1/P1.esch2。
- 按 JLCEDA Pro V3 行式 JSON（header||body|）解析源数据。
- 读取并校验 PCB COMPONENT 及其 ATTR（Designator、Value、Footprint）与 PAD_NET，
  同时解析 SCH P1.esch2 提取器件属性与引脚网络进行交叉校验。
- 量化核查:
  * 同字母 S/L（A-S vs A-L、B-S vs B-L）：铜层图元/过孔/外形/布局一致，
    仅 R5 Value 由 3.30k 改为 15.0k。
  * 同规格 A/B（A-S vs B-S、A-L vs B-L）：布局/外形/Value 不动，
    仅 R1.2、R2.2 网络及对应 3V3/GND 铜线（与过孔）和板别标注变化。
- 输出结构化 JSON；全部通过退出码为 0，任一失败返回退出码 1。
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

VARIANTS: Tuple[str, ...] = ("A-S", "A-L", "B-S", "B-L")

EXPECTED_R5_OHMS: Dict[str, float] = {
    "S": 3300.0,
    "L": 15000.0,
}

ID_BITS: Dict[str, Tuple[int, int, int]] = {
    "A": (1, 0, 1),
    "B": (0, 1, 1),
}

BASE_PIN_NETS: Dict[str, str] = {
    "J1.1": "GND",
    "J1.2": "3V3",
    "J1.3": "ID2",
    "J1.4": "ID1",
    "J1.5": "ID0",
    "J1.6": "SKU",
    "J1.7": "3V3",
    "J1.8": "GND",
    "R1.1": "ID2",
    "R2.1": "ID1",
    "R3.1": "ID0",
    "R4.1": "3V3",
    "R4.2": "SKU",
    "R5.1": "SKU",
    "R5.2": "GND",
    "C1.1": "3V3",
    "C1.2": "GND",
    "C2.1": "SKU",
    "C2.2": "GND",
    "R6.1": "3V3",
    "R6.2": "LED_A",
    "D1.1": "GND",
    "D1.2": "LED_A",
}

ALLOWED_AB_COPPER_NETS: Set[str] = {"3V3", "GND"}
COORD_ROUND = 3
OHM_TOL = 1.0
SAMPLE_LIMIT = 50


def expected_pin_nets(variant: str) -> Dict[str, str]:
    board = variant.split("-", 1)[0]
    bits = ID_BITS[board]
    nets = dict(BASE_PIN_NETS)
    nets["R1.2"] = "3V3" if bits[0] == 1 else "GND"
    nets["R2.2"] = "3V3" if bits[1] == 1 else "GND"
    nets["R3.2"] = "3V3" if bits[2] == 1 else "GND"
    return nets


def norm_net(name: Any) -> str:
    return "" if name is None else str(name).strip()


def parse_ohms(text: Any) -> Optional[float]:
    """解析常见阻值写法（如 3.30k、3.30kΩ、3k3、3300Ω、15.0kΩ ±1%）。"""
    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    # 排除明显电容/电感/电流单位
    if re.search(r"\d\s*(?:[pnuμµ]F|F|mH|uH|μH|µH|nH|V|A|mA)\b", raw, re.IGNORECASE):
        return None
    s = raw.replace("Ω", "").replace("ω", "")
    s = re.sub(r"ohms?", "", s, flags=re.IGNORECASE)
    s = re.sub(r"±\s*\d+(?:\.\d+)?\s*%", "", s)
    s = re.sub(r"\b\d+(?:\.\d+)?\s*%", "", s)
    token = s.strip().split()[0] if s.strip() else ""
    if not token:
        return None
    # 如 3k3, 15k0, 4r7
    m = re.match(r"^(\d+)([RrKkMm])(\d+)$", token)
    if m:
        mult = {"R": 1.0, "K": 1e3, "M": 1e6}[m.group(2).upper()]
        return float(f"{m.group(1)}.{m.group(3)}") * mult
    # 如 3.30k, 15.0K, 3300, 100R
    m = re.match(r"^(\d+(?:\.\d+)?)([RrKkMm]?)$", token)
    if m:
        mult = {"": 1.0, "R": 1.0, "K": 1e3, "M": 1e6}[m.group(2).upper()]
        return float(m.group(1)) * mult
    return None


def parse_id_field(raw_id: Any) -> Any:
    if isinstance(raw_id, str) and raw_id.startswith("[") and raw_id.endswith("]"):
        try:
            return json.loads(raw_id)
        except json.JSONDecodeError:
            return raw_id
    return raw_id


def unwrap_ref_attr(val: Any) -> Tuple[str, str]:
    """从属性字符串或 JSON 封装对象中提取 (name_or_val, uuid)。"""
    if val is None:
        return "", ""
    if isinstance(val, dict):
        return str(val.get("name") or val.get("title") or "").strip(), str(val.get("uuid") or "").strip()
    s = str(val).strip()
    if s.startswith("{") and s.endswith("}"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                return (
                    str(obj.get("name") or obj.get("title") or "").strip(),
                    str(obj.get("uuid") or "").strip(),
                )
        except json.JSONDecodeError:
            pass
    return s, s


def rnum(val: Any) -> float:
    if isinstance(val, bool):
        return 0.0
    try:
        v = float(val)
        if not math.isfinite(v):
            return 0.0
        r = round(v, COORD_ROUND)
        return 0.0 if r == -0.0 else r
    except (TypeError, ValueError):
        return 0.0


def norm_angle(val: Any) -> float:
    a = rnum(val) % 360.0
    return 0.0 if abs(a - 360.0) < 1e-9 or a == -0.0 else round(a, COORD_ROUND)


def normalize_json(obj: Any) -> Any:
    if isinstance(obj, list):
        return [normalize_json(x) for x in obj]
    if isinstance(obj, dict):
        return {k: normalize_json(v) for k, v in sorted(obj.items())}
    if isinstance(obj, float):
        return rnum(obj)
    return obj


def canonical_json(obj: Any) -> str:
    return json.dumps(normalize_json(obj), ensure_ascii=False, separators=(",", ":"))


def line_len(ln: Tuple[Any, ...]) -> float:
    # (layer, net, x1, y1, x2, y2, width)
    return math.hypot(ln[4] - ln[2], ln[5] - ln[3])

def parse_v3_file(path: Path) -> Tuple[List[Dict[str, Any]], List[str]]:
    """按 JLCEDA Pro V3 行式 JSON（header||body|）解析文件，按 DOCHEAD 分段并按 ticket 取最新记录。"""
    errors: List[str] = []
    try:
        text = path.read_text(encoding="utf-8-sig")
    except Exception as exc:
        return [], [f"读取失败: {path}: {exc}"]

    docs: List[Dict[str, Any]] = []
    deleted_uuids: Set[str] = set()
    cur_doc: Optional[Dict[str, Any]] = None

    for line_no, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        if "||" not in line:
            errors.append(f"{path.name}:{line_no}: 缺少 '||' 分隔符")
            continue
        h_raw, b_raw = line.split("||", 1)
        if b_raw.endswith("|"):
            b_raw = b_raw[:-1]
        try:
            head = json.loads(h_raw)
        except json.JSONDecodeError as exc:
            errors.append(f"{path.name}:{line_no}: header JSON 错误: {exc}")
            continue
        if not isinstance(head, dict) or "type" not in head:
            errors.append(f"{path.name}:{line_no}: header 缺少 type")
            continue

        rtype = str(head["type"])
        rid = head.get("id")
        ticket = head.get("ticket", 0)
        ticket_num = float(ticket) if isinstance(ticket, (int, float)) and not isinstance(ticket, bool) else 0.0

        if rtype == "DOCHEAD":
            try:
                obj = json.loads(b_raw)
            except json.JSONDecodeError as exc:
                errors.append(f"{path.name}:{line_no}: DOCHEAD body JSON 错误: {exc}")
                cur_doc = None
                continue
            if not isinstance(obj, dict) or "docType" not in obj:
                errors.append(f"{path.name}:{line_no}: DOCHEAD 缺少 docType")
                cur_doc = None
                continue
            cur_doc = {
                "docType": str(obj.get("docType", "")),
                "uuid": str(obj.get("uuid", "")),
                "client": str(obj.get("client", "")),
                "head": obj,
                "records": {},
            }
            docs.append(cur_doc)
            continue

        if cur_doc is None:
            continue

        if rtype == "DELETE_DOC":
            if cur_doc["uuid"]:
                deleted_uuids.add(cur_doc["uuid"])
            cur_doc["_deleted"] = True
            continue

        if b_raw in ("", '""'):
            obj = None
        else:
            try:
                obj = json.loads(b_raw)
            except json.JSONDecodeError as exc:
                errors.append(f"{path.name}:{line_no}: body JSON 错误: {exc}")
                continue

        id_key = json.dumps(rid, sort_keys=True, ensure_ascii=False)
        key = (rtype, id_key)
        recs = cur_doc["records"]
        client = cur_doc["client"]
        if obj is None:
            if rtype != "ELE_PLACEHOLDER" and key in recs:
                prev = recs[key]
                if ticket_num > prev["ticket"] or (ticket_num == prev["ticket"] and client <= prev["client"]):
                    del recs[key]
            continue
        prev = recs.get(key)
        if prev is None or ticket_num > prev["ticket"] or (ticket_num == prev["ticket"] and client <= prev["client"]):
            recs[key] = {
                "type": rtype,
                "id": rid,
                "ticket": ticket_num,
                "client": client,
                "obj": obj,
                "line": line_no,
            }

    merged: Dict[Tuple[str, str], Dict[str, Any]] = {}
    order: List[Tuple[str, str]] = []
    for d in docs:
        if d.get("_deleted") or (d["uuid"] and d["uuid"] in deleted_uuids):
            continue
        dk = (d["docType"], d["uuid"])
        if dk not in merged:
            merged[dk] = d
            order.append(dk)
        else:
            target = merged[dk]["records"]
            for k, rec in d["records"].items():
                prev = target.get(k)
                if prev is None or rec["ticket"] > prev["ticket"] or (
                    rec["ticket"] == prev["ticket"] and rec["client"] <= prev["client"]
                ):
                    target[k] = rec
    return [merged[dk] for dk in order], errors


DEFAULT_LAYER_TYPES: Dict[int, str] = {
    1: "TOP",
    2: "BOTTOM",
    3: "TOP_SILK",
    4: "BOT_SILK",
    5: "TOP_SOLDER_MASK",
    6: "BOT_SOLDER_MASK",
    7: "TOP_PASTE_MASK",
    8: "BOT_PASTE_MASK",
    9: "TOP_ASSEMBLY",
    10: "BOT_ASSEMBLY",
    11: "OUTLINE",
    12: "MULTI",
}
COPPER_LAYER_TYPES = {"TOP", "BOTTOM", "SIGNAL", "PLANE"}
SILK_LAYER_TYPES = {"TOP_SILK", "BOT_SILK"}
OUTLINE_LAYER_TYPES = {"OUTLINE"}


def _layer_kind(layer_id: Any, layer_types: Dict[int, str]) -> str:
    if not isinstance(layer_id, int) or isinstance(layer_id, bool):
        return "UNKNOWN"
    lt = layer_types.get(layer_id)
    if lt is None:
        if 15 <= layer_id <= 46:
            return "COPPER"
        return "UNKNOWN"
    if lt in COPPER_LAYER_TYPES:
        return "COPPER"
    if lt in SILK_LAYER_TYPES:
        return "SILK"
    if lt in OUTLINE_LAYER_TYPES:
        return "OUTLINE"
    return "OTHER"


def _transform_fp_pt(lx: float, ly: float, cx: float, cy: float, angle_deg: float, layer: int) -> Tuple[float, float]:
    if layer == 2:
        ly = -ly
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    return (rnum(cx + lx * ca - ly * sa), rnum(cy + lx * sa + ly * ca))


def _fp_pad_signature(fp_doc: Dict[str, Any]) -> Tuple[Any, ...]:
    ox, oy = 0.0, 0.0
    pads: List[Tuple[Any, ...]] = []
    for r in fp_doc["records"].values():
        rt, obj = r["type"], r["obj"]
        if not isinstance(obj, dict):
            continue
        if rt == "CANVAS":
            ox = rnum(obj.get("originX"))
            oy = rnum(obj.get("originY"))
        elif rt == "PAD":
            dp = obj.get("defaultPad") if isinstance(obj.get("defaultPad"), dict) else {}
            hl = obj.get("hole") if isinstance(obj.get("hole"), dict) else {}
            pads.append((
                str(obj.get("num") or ""),
                int(obj.get("layerId") or 0),
                rnum((obj.get("centerX") or 0.0) - ox),
                rnum((obj.get("centerY") or 0.0) - oy),
                norm_angle(obj.get("padAngle")),
                str(dp.get("padType") or ""),
                rnum(dp.get("width")),
                rnum(dp.get("height")),
                str(hl.get("holeType") or ""),
                rnum(hl.get("width")),
                rnum(hl.get("height")),
                bool(obj.get("plated", True)),
            ))
    return tuple(sorted(pads))


def _extract_outline_bbox(outline_items: Sequence[Tuple[Any, ...]]) -> Optional[Dict[str, float]]:
    xs: List[float] = []
    ys: List[float] = []
    for item in outline_items:
        kind = item[0]
        if kind == "LINE":
            xs.extend([item[1], item[3]])
            ys.extend([item[2], item[4]])
        elif kind == "POLY":
            try:
                path = json.loads(item[3])
            except (IndexError, json.JSONDecodeError, TypeError):
                continue
            if isinstance(path, list) and len(path) == 1 and isinstance(path[0], list):
                path = path[0]
            if isinstance(path, list) and len(path) >= 5 and path[0] == "R":
                x, y, w, h = rnum(path[1]), rnum(path[2]), rnum(path[3]), rnum(path[4])
                xs.extend([x, x + w])
                ys.extend([y - h, y])
            elif isinstance(path, list):
                i = 0
                while i < len(path):
                    if isinstance(path[i], str):
                        i += 1
                        continue
                    if i + 1 < len(path) and isinstance(path[i], (int, float)) and isinstance(path[i + 1], (int, float)):
                        xs.append(rnum(path[i]))
                        ys.append(rnum(path[i + 1]))
                        i += 2
                    else:
                        i += 1
    if not xs or not ys:
        return None
    xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
    return {
        "xmin_mil": rnum(xmin),
        "ymin_mil": rnum(ymin),
        "xmax_mil": rnum(xmax),
        "ymax_mil": rnum(ymax),
        "width_mil": rnum(xmax - xmin),
        "height_mil": rnum(ymax - ymin),
        "width_mm": round((xmax - xmin) * 0.0254, 4),
        "height_mm": round((ymax - ymin) * 0.0254, 4),
    }

def _resolve_footprint_meta(
    fp_raw: Any,
    dev_raw: Any,
    footprints: Dict[str, Dict[str, Any]],
    devices: Dict[str, Dict[str, Any]],
) -> Tuple[str, str, Optional[Tuple[Any, ...]], Optional[Dict[str, Any]]]:
    """返回 (display_name, raw_uuid_or_str, pad_signature, fp_doc_or_none)。"""
    fp_name, fp_uuid = unwrap_ref_attr(fp_raw)
    if not (fp_uuid and fp_uuid in footprints):
        _, dev_uuid = unwrap_ref_attr(dev_raw)
        if dev_uuid and dev_uuid in devices:
            meta = devices[dev_uuid]
            attrs = meta.get("attributes") if isinstance(meta.get("attributes"), dict) else {}
            if attrs.get("Footprint"):
                fn2, fu2 = unwrap_ref_attr(attrs.get("Footprint"))
                if fu2 in footprints:
                    fp_name, fp_uuid = (fp_name or fn2), fu2
    if fp_uuid and fp_uuid in footprints:
        fp_doc = footprints[fp_uuid]
        title = ""
        for r in fp_doc["records"].values():
            if r["type"] == "META" and isinstance(r["obj"], dict):
                title = str(r["obj"].get("title") or "").strip()
                break
        disp = title or fp_name or fp_uuid
        return disp, fp_uuid, _fp_pad_signature(fp_doc), fp_doc
    return (fp_name or fp_uuid), fp_uuid, None, None


def parse_pcb(pcb_path: Path) -> Dict[str, Any]:
    docs, errors = parse_v3_file(pcb_path)
    pcb_docs = [d for d in docs if d["docType"] == "PCB"]
    if not pcb_docs:
        return {
            "file": str(pcb_path),
            "parse_errors": errors + ["未找到 docType='PCB' 的 DOCHEAD"],
        }
    if len(pcb_docs) > 1:
        errors.append(f"存在 {len(pcb_docs)} 个 PCB DOCHEAD，仅核查首个")

    footprints: Dict[str, Dict[str, Any]] = {
        d["uuid"]: d for d in docs if d["docType"] == "FOOTPRINT" and d["uuid"]
    }
    devices: Dict[str, Dict[str, Any]] = {}
    for d in docs:
        if d["docType"] == "DEVICE" and d["uuid"]:
            meta = next(
                (r["obj"] for r in d["records"].values() if r["type"] == "META" and isinstance(r["obj"], dict)),
                {},
            )
            devices[d["uuid"]] = meta

    pcb_doc = pcb_docs[0]
    records = list(pcb_doc["records"].values())

    layer_types: Dict[int, str] = dict(DEFAULT_LAYER_TYPES)
    for rec in records:
        if rec["type"] == "LAYER" and isinstance(rec["obj"], dict):
            lid = parse_id_field(rec["id"])
            if isinstance(lid, list) and len(lid) >= 2 and isinstance(lid[1], int):
                lt = rec["obj"].get("layerType")
                if isinstance(lt, str):
                    layer_types[lid[1]] = lt

    comp_raw: Dict[str, Dict[str, Any]] = {}
    comp_attrs: Dict[str, Dict[str, Any]] = collections.defaultdict(dict)
    comp_attr_keys: Dict[str, List[str]] = collections.defaultdict(list)
    pad_net_recs: List[Dict[str, Any]] = []
    copper_lines: List[Tuple[Any, ...]] = []
    copper_arcs: List[Tuple[Any, ...]] = []
    copper_other: List[Tuple[Any, ...]] = []
    vias: List[Tuple[Any, ...]] = []
    outline: List[Tuple[Any, ...]] = []
    labels: List[Tuple[Any, ...]] = []

    for rec in records:
        rt = rec["type"]
        obj = rec["obj"]
        if not isinstance(obj, dict):
            continue

        if rt == "COMPONENT":
            comp_raw[str(rec["id"])] = obj
        elif rt == "ATTR":
            pid = obj.get("parentId")
            key = obj.get("key")
            if pid and isinstance(key, str) and key:
                spid = str(pid)
                comp_attrs[spid][key] = obj.get("value")
                comp_attr_keys[spid].append(key)
        elif rt == "PAD_NET":
            pad_net_recs.append(rec)
        elif rt == "LINE":
            ly = obj.get("layerId")
            lkind = _layer_kind(ly, layer_types)
            if lkind == "COPPER":
                a = (rnum(obj.get("startX")), rnum(obj.get("startY")))
                b = (rnum(obj.get("endX")), rnum(obj.get("endY")))
                if b < a:
                    a, b = b, a
                net = norm_net(obj.get("netName"))
                copper_lines.append((int(ly), net, a[0], a[1], b[0], b[1], rnum(obj.get("width"))))
            elif lkind == "OUTLINE":
                a = (rnum(obj.get("startX")), rnum(obj.get("startY")))
                b = (rnum(obj.get("endX")), rnum(obj.get("endY")))
                if b < a:
                    a, b = b, a
                outline.append(("LINE", a[0], a[1], b[0], b[1], rnum(obj.get("width"))))
        elif rt == "ARC":
            ly = obj.get("layerId")
            lkind = _layer_kind(ly, layer_types)
            if lkind == "COPPER":
                net = norm_net(obj.get("netName"))
                copper_arcs.append((
                    int(ly),
                    net,
                    rnum(obj.get("startX")),
                    rnum(obj.get("startY")),
                    rnum(obj.get("endX")),
                    rnum(obj.get("endY")),
                    rnum(obj.get("angle")),
                    rnum(obj.get("width")),
                ))
            elif lkind == "OUTLINE":
                outline.append((
                    "ARC",
                    rnum(obj.get("startX")),
                    rnum(obj.get("startY")),
                    rnum(obj.get("endX")),
                    rnum(obj.get("endY")),
                    rnum(obj.get("angle")),
                    rnum(obj.get("width")),
                ))
        elif rt == "POLY":
            ly = obj.get("layerId")
            lkind = _layer_kind(ly, layer_types)
            if lkind == "OUTLINE" or obj.get("polyType") == "BOARD_OUTLINE":
                outline.append(("POLY", int(ly or 0), rnum(obj.get("width")), canonical_json(obj.get("path"))))
            elif lkind == "COPPER":
                copper_other.append((
                    "POLY",
                    int(ly),
                    norm_net(obj.get("netName")),
                    rnum(obj.get("width")),
                    canonical_json(obj.get("path")),
                ))
        elif rt in ("POUR", "POURED", "FILL", "TEARDROP", "REGION"):
            ly = obj.get("layerId")
            lkind = _layer_kind(ly, layer_types)
            if lkind == "COPPER" or rt in ("POUR", "POURED"):
                if rt == "REGION" and obj.get("regionType") == "PROHIBIT":
                    continue
                copper_other.append((
                    rt,
                    int(ly) if isinstance(ly, int) and not isinstance(ly, bool) else -1,
                    norm_net(obj.get("netName")),
                    canonical_json(obj.get("path")),
                ))
        elif rt == "PAD":
            copper_other.append((
                "FREE_PAD",
                int(obj.get("layerId") or 0),
                norm_net(obj.get("netName")),
                str(obj.get("num") or ""),
                rnum(obj.get("centerX")),
                rnum(obj.get("centerY")),
                canonical_json(obj.get("defaultPad")),
                canonical_json(obj.get("hole")),
            ))
        elif rt == "VIA":
            net = norm_net(obj.get("netName"))
            vias.append((
                net,
                rnum(obj.get("centerX")),
                rnum(obj.get("centerY")),
                rnum(obj.get("holeDiameter")),
                rnum(obj.get("viaDiameter")),
                str(obj.get("viaType") or "NORMAL"),
                obj.get("startLayerId"),
                obj.get("endLayerId"),
            ))
        elif rt == "STRING":
            ly = obj.get("layerId")
            lkind = _layer_kind(ly, layer_types)
            if lkind in ("SILK", "OTHER"):
                labels.append((
                    int(ly) if isinstance(ly, int) and not isinstance(ly, bool) else 0,
                    rnum(obj.get("x")),
                    rnum(obj.get("y")),
                    norm_angle(obj.get("angle")),
                    bool(obj.get("mirror", False)),
                    str(obj.get("text") or ""),
                ))

    components: Dict[str, Dict[str, Any]] = {}
    cid_to_ref: Dict[str, str] = {}
    dup_refs: List[str] = []
    missing_attrs: List[str] = []

    for cid, obj in sorted(comp_raw.items()):
        attrs = comp_attrs.get(cid, {})
        inline = obj.get("attrs") if isinstance(obj.get("attrs"), dict) else {}
        des_raw = attrs.get("Designator") if attrs.get("Designator") not in (None, "") else inline.get("Designator")
        des = str(des_raw or "").strip()
        if not des:
            errors.append(f"PCB COMPONENT {cid} 缺少 Designator ATTR")
            continue
        if des in components:
            dup_refs.append(des)

        val_raw = attrs.get("Value") if "Value" in attrs and attrs.get("Value") is not None else inline.get("Value")
        val = "" if val_raw is None else str(val_raw).strip()
        if "Value" not in attrs and "Value" not in inline:
            missing_attrs.append(f"{des}.Value")

        fp_raw = attrs.get("Footprint") if attrs.get("Footprint") not in (None, "") else inline.get("Footprint")
        dev_raw = attrs.get("Device") if attrs.get("Device") not in (None, "") else inline.get("DeviceName")
        if fp_raw in (None, "") and dev_raw in (None, ""):
            missing_attrs.append(f"{des}.Footprint")
        fp_name, fp_uuid, fp_pad_sig, _ = _resolve_footprint_meta(fp_raw, dev_raw, footprints, devices)

        cid_to_ref[cid] = des
        components[des] = {
            "id": cid,
            "designator": des,
            "value": val,
            "footprint": fp_name,
            "footprint_ref": fp_uuid,
            "footprint_sig": fp_pad_sig,
            "layer": int(obj.get("layerId") or 0),
            "x": rnum(obj.get("x")),
            "y": rnum(obj.get("y")),
            "angle": norm_angle(obj.get("angle")),
        }

    pad_nets: Dict[str, str] = {}
    orphan_pad_nets: List[str] = []
    for rec in pad_net_recs:
        hid = parse_id_field(rec["id"])
        if not isinstance(hid, list) or len(hid) < 3 or hid[0] != "PAD_NET":
            errors.append(f"PAD_NET id 格式非法: {rec['id']}")
            continue
        cid = str(hid[1])
        pnum = str(hid[2])
        ref = cid_to_ref.get(cid)
        if not ref:
            orphan_pad_nets.append(f"{cid}.{pnum}")
            errors.append(f"PAD_NET 引用了未知器件 {cid} (pin {pnum})")
            continue
        net_str = norm_net(rec["obj"].get("padNet"))
        pin_key = f"{ref}.{pnum}"
        if pin_key in pad_nets and pad_nets[pin_key] != net_str:
            errors.append(f"PAD_NET 冲突: {pin_key} ({pad_nets[pin_key]!r} vs {net_str!r})")
        pad_nets[pin_key] = net_str

    # 布局指纹：使用封装名 + 焊盘签名（若有）以避免跨工程重导 UUID 变更产生误报
    layout: Dict[str, Dict[str, Any]] = {}
    for ref, c in sorted(components.items()):
        layout[ref] = {
            "layer": c["layer"],
            "x": c["x"],
            "y": c["y"],
            "angle": c["angle"],
            "footprint": c["footprint"],
            "footprint_sig": list(c["footprint_sig"]) if c["footprint_sig"] is not None else None,
        }

    outline_sorted = sorted(outline, key=lambda x: canonical_json(x))
    copper_lines_sorted = sorted(copper_lines)
    copper_arcs_sorted = sorted(copper_arcs)
    copper_other_sorted = sorted(copper_other, key=lambda x: canonical_json(x))
    vias_sorted = sorted(vias, key=lambda x: canonical_json(x))
    labels_sorted = sorted(labels)

    return {
        "file": str(pcb_path),
        "parse_errors": errors,
        "duplicate_designators": sorted(set(dup_refs)),
        "missing_attrs": sorted(set(missing_attrs)),
        "orphan_pad_nets": sorted(orphan_pad_nets),
        "components": components,
        "layout": layout,
        "pad_nets": dict(sorted(pad_nets.items())),
        "copper_lines": copper_lines_sorted,
        "copper_arcs": copper_arcs_sorted,
        "copper_other": copper_other_sorted,
        "vias": vias_sorted,
        "outline": outline_sorted,
        "outline_bbox": _extract_outline_bbox(outline_sorted),
        "labels": labels_sorted,
    }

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


def _norm_y(val: Any, y_dir: Optional[str]) -> float:
    v = float(val or 0.0)
    return -v if (y_dir is None or y_dir == "down") else v


def _transform_pin(lx: float, ly: float, cx: float, cy: float, rot_deg: float, mirror: bool) -> Tuple[float, float]:
    px = -lx if mirror else lx
    py = ly
    rad = math.radians(rot_deg % 360.0)
    ca, sa = round(math.cos(rad), 12), round(math.sin(rad), 12)
    return (round(cx + px * ca - py * sa, 3), round(cy + px * sa + py * ca, 3))


def parse_sch(sch_path: Path) -> Dict[str, Any]:
    docs, errors = parse_v3_file(sch_path)
    symbols: Dict[str, Dict[str, Any]] = {}
    devices: Dict[str, Dict[str, Any]] = {}
    pages: List[Dict[str, Any]] = []

    for d in docs:
        dt = d["docType"]
        recs = d["records"]
        if dt == "SYMBOL":
            pins_raw = {str(r["id"]): r["obj"] for r in recs.values() if r["type"] == "PIN" and isinstance(r["obj"], dict)}
            pin_attrs: Dict[str, Dict[str, Any]] = collections.defaultdict(dict)
            sym_attrs: Dict[str, Any] = {}
            for r in recs.values():
                if r["type"] != "ATTR" or not isinstance(r["obj"], dict):
                    continue
                a = r["obj"]
                pid, k = a.get("parentId"), a.get("key")
                if pid and str(pid) in pins_raw and isinstance(k, str) and k:
                    pin_attrs[str(pid)][k] = a.get("value")
                elif isinstance(k, str) and k and a.get("value") is not None:
                    sym_attrs[k] = a.get("value")
            pins = [
                {
                    "id": pid,
                    "partId": p.get("partId"),
                    "x": float(p.get("x", 0.0)),
                    "y": _norm_y(p.get("y", 0.0), p.get("yAxisDirection")),
                    "number": str(pin_attrs[pid].get("Pin Number") or pin_attrs[pid].get("Pin Name") or pid).strip(),
                }
                for pid, p in pins_raw.items()
            ]
            meta_rec = next((r["obj"] for r in recs.values() if r["type"] == "META" and isinstance(r["obj"], dict)), {})
            symbols[d["uuid"]] = {
                "title": str(meta_rec.get("title") or ""),
                "docType": meta_rec.get("docType"),
                "pins": pins,
                "attrs": sym_attrs,
            }
        elif dt == "DEVICE":
            meta_rec = next((r["obj"] for r in recs.values() if r["type"] == "META" and isinstance(r["obj"], dict)), {})
            devices[d["uuid"]] = meta_rec
        elif dt == "SCH_PAGE":
            pages.append(d)

    if not pages:
        return {
            "file": str(sch_path),
            "parse_errors": errors + ["未找到 docType='SCH_PAGE' 的 DOCHEAD"],
            "page_count": 0,
            "components": {},
            "pin_nets": {},
            "net_conflicts": [],
            "missing_symbol_components": [],
            "texts": [],
        }

    uf = _UnionFind()
    pt_nodes: Dict[Tuple[int, int], List[str]] = collections.defaultdict(list)
    net_label_nodes: Dict[str, List[str]] = collections.defaultdict(list)
    pin_node_map: Dict[str, str] = {}
    components: Dict[str, Dict[str, Any]] = {}
    dup_refs: List[str] = []
    missing_sym_comps: List[str] = []
    texts: List[str] = []

    def qpt(x: float, y: float) -> Tuple[int, int]:
        return (int(round(x * 10)), int(round(y * 10)))

    for page in pages:
        puuid = page["uuid"]
        recs = list(page["records"].values())
        attrs_by_parent: Dict[str, Dict[str, Any]] = collections.defaultdict(dict)
        wire_ids: Set[str] = set()
        lines_by_wire: Dict[str, List[Tuple[Tuple[float, float], Tuple[float, float]]]] = collections.defaultdict(list)
        comps_raw: Dict[str, Dict[str, Any]] = {}

        for r in recs:
            rt, obj = r["type"], r["obj"]
            if not isinstance(obj, dict):
                continue
            if rt == "ATTR":
                pid, k = obj.get("parentId"), obj.get("key")
                if pid and isinstance(k, str) and k:
                    attrs_by_parent[str(pid)][k] = obj.get("value")
            elif rt == "WIRE":
                wire_ids.add(str(r["id"]))
            elif rt == "LINE":
                lg = str(obj.get("lineGroup") or "")
                if lg:
                    yd = obj.get("yAxisDirection")
                    p1 = (float(obj.get("startX", 0.0)), _norm_y(obj.get("startY", 0.0), yd))
                    p2 = (float(obj.get("endX", 0.0)), _norm_y(obj.get("endY", 0.0), yd))
                    lines_by_wire[lg].append((p1, p2))
            elif rt == "COMPONENT":
                comps_raw[str(r["id"])] = obj
            elif rt == "TEXT":
                v = str(obj.get("value") or "").strip()
                if v:
                    texts.append(v)

        for wid in wire_ids:
            wnode = f"W:{puuid}:{wid}"
            uf.find(wnode)
            wnet = attrs_by_parent.get(wid, {}).get("NET")
            if wnet:
                net_label_nodes[norm_net(wnet)].append(wnode)
            for p1, p2 in lines_by_wire.get(wid, []):
                pt_nodes[qpt(*p1)].append(wnode)
                pt_nodes[qpt(*p2)].append(wnode)

        for cid, cobj in comps_raw.items():
            cattrs = attrs_by_parent.get(cid, {})
            emb = cobj.get("attrs") if isinstance(cobj.get("attrs"), dict) else {}
            _, sym_uuid = unwrap_ref_attr(cattrs.get("Symbol") or emb.get("SymbolName"))
            _, dev_uuid = unwrap_ref_attr(cattrs.get("Device") or emb.get("DeviceName"))
            sym = symbols.get(sym_uuid, {"title": "", "docType": None, "pins": [], "attrs": {}})
            dev = devices.get(dev_uuid, {})
            dev_attrs = dev.get("attributes") if isinstance(dev.get("attributes"), dict) else {}

            def eff(*keys: str) -> str:
                for src in (cattrs, dev_attrs, sym.get("attrs", {})):
                    for k in keys:
                        val = src.get(k)
                        if val not in (None, ""):
                            return str(val)
                return ""

            des = eff("Designator").strip()
            global_net = eff("Global Net Name").strip()
            part_id = cobj.get("partId")
            sym_pins = sym.get("pins", [])
            active_pins = (
                [p for p in sym_pins if p.get("partId") == part_id]
                if (part_id and any(p.get("partId") == part_id for p in sym_pins))
                else sym_pins
            )
            if not active_pins:
                if des:
                    missing_sym_comps.append(des)
                    components[des] = {
                        "designator": des,
                        "value": eff("Value", "Name").strip(),
                        "footprint": unwrap_ref_attr(eff("Footprint"))[0],
                    }
                continue

            cx = float(cobj.get("x", 0.0))
            cy = _norm_y(cobj.get("y", 0.0), cobj.get("yAxisDirection"))
            rot = float(cobj.get("rotation") or 0.0)
            mirror = bool(cobj.get("isMirror", False))

            is_netflag = bool(global_net) or (sym.get("docType") in (18, 19)) or (not des and len(active_pins) == 1)
            if is_netflag:
                nname = global_net or sym.get("title") or eff("Name")
                for p in active_pins:
                    wx, wy = _transform_pin(p["x"], p["y"], cx, cy, rot, mirror)
                    fnode = f"F:{puuid}:{cid}:{p['id']}"
                    uf.find(fnode)
                    pt_nodes[qpt(wx, wy)].append(fnode)
                    if nname:
                        net_label_nodes[norm_net(nname)].append(fnode)
                continue

            if des:
                if des in components:
                    dup_refs.append(des)
                components[des] = {
                    "designator": des,
                    "value": eff("Value", "Name").strip(),
                    "footprint": unwrap_ref_attr(eff("Footprint"))[0],
                }
            for p in active_pins:
                wx, wy = _transform_pin(p["x"], p["y"], cx, cy, rot, mirror)
                pnode = f"P:{puuid}:{cid}:{p['number']}"
                uf.find(pnode)
                pt_nodes[qpt(wx, wy)].append(pnode)
                if des:
                    pin_node_map[f"{des}.{p['number']}"] = pnode

        # 处理正交导线上的 T 型节点连接
        all_pts = list(pt_nodes.keys())
        for wid in wire_ids:
            wnode = f"W:{puuid}:{wid}"
            for (x1, y1), (x2, y2) in lines_by_wire.get(wid, []):
                qx1, qy1 = qpt(x1, y1)
                qx2, qy2 = qpt(x2, y2)
                if qx1 == qx2:
                    ymin, ymax = (qy1, qy2) if qy1 <= qy2 else (qy2, qy1)
                    for px, py in all_pts:
                        if px == qx1 and ymin <= py <= ymax:
                            pt_nodes[(px, py)].append(wnode)
                elif qy1 == qy2:
                    xmin, xmax = (qx1, qx2) if qx1 <= qx2 else (qx2, qx1)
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
    pin_nets: Dict[str, str] = {}
    for pk, nd in sorted(pin_node_map.items()):
        names = sorted(root_names.get(uf.find(nd), set()))
        if len(names) > 1:
            net_conflicts.append({"pin": pk, "names": names})
        pin_nets[pk] = names[0] if names else ""

    return {
        "file": str(sch_path),
        "parse_errors": errors,
        "page_count": len(pages),
        "duplicate_designators": sorted(set(dup_refs)),
        "missing_symbol_components": sorted(set(missing_sym_comps)),
        "components": components,
        "pin_nets": pin_nets,
        "net_conflicts": net_conflicts,
        "texts": sorted(texts),
    }

def locate_projects(root: Path) -> Dict[str, Path]:
    found: Dict[str, Path] = {}
    for var in VARIANTS:
        fname = f"TraceKey-{var}.eprj3"
        matches = sorted(p for p in root.rglob(fname) if p.is_file())
        if len(matches) == 1:
            found[var] = matches[0]
        elif len(matches) > 1:
            raise ValueError(f"发现多个 {fname}: {[str(m) for m in matches]}")
    return found


def _diff_layout(a_layout: Dict[str, Dict[str, Any]], b_layout: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    diffs: Dict[str, Any] = {}
    for ref in sorted(set(a_layout) | set(b_layout)):
        av, bv = a_layout.get(ref), b_layout.get(ref)
        if av != bv:
            field_diffs: Dict[str, Any] = {}
            if av is None or bv is None:
                diffs[ref] = {"a": av, "b": bv}
                continue
            for k in sorted(set(av) | set(bv)):
                if av.get(k) != bv.get(k):
                    field_diffs[k] = {"a": av.get(k), "b": bv.get(k)}
            diffs[ref] = field_diffs
    return diffs


def _summarize_line_diff(removed: Sequence[Tuple[Any, ...]], added: Sequence[Tuple[Any, ...]]) -> Dict[str, Any]:
    def _fmt(ln: Tuple[Any, ...]) -> Dict[str, Any]:
        return {
            "layer": ln[0],
            "net": ln[1],
            "start": [ln[2], ln[3]],
            "end": [ln[4], ln[5]],
            "width_mil": ln[6],
            "length_mil": round(line_len(ln), 3),
        }

    rem_by_net: Dict[str, int] = collections.Counter(ln[1] for ln in removed)
    add_by_net: Dict[str, int] = collections.Counter(ln[1] for ln in added)
    rem_len_by_net: Dict[str, float] = collections.defaultdict(float)
    add_len_by_net: Dict[str, float] = collections.defaultdict(float)
    for ln in removed:
        rem_len_by_net[ln[1]] += line_len(ln)
    for ln in added:
        add_len_by_net[ln[1]] += line_len(ln)

    return {
        "removed_count": len(removed),
        "added_count": len(added),
        "removed_length_mil": round(sum(line_len(ln) for ln in removed), 3),
        "added_length_mil": round(sum(line_len(ln) for ln in added), 3),
        "removed_by_net": dict(sorted(rem_by_net.items())),
        "added_by_net": dict(sorted(add_by_net.items())),
        "removed_length_by_net_mil": {k: round(v, 3) for k, v in sorted(rem_len_by_net.items())},
        "added_length_by_net_mil": {k: round(v, 3) for k, v in sorted(add_len_by_net.items())},
        "removed_samples": [_fmt(ln) for ln in removed[:SAMPLE_LIMIT]],
        "added_samples": [_fmt(ln) for ln in added[:SAMPLE_LIMIT]],
    }


def _multiset_diff(seq_a: Sequence[Any], seq_b: Sequence[Any]) -> Tuple[List[Any], List[Any]]:
    ca = collections.Counter(seq_a)
    cb = collections.Counter(seq_b)
    removed = list((ca - cb).elements())
    added = list((cb - ca).elements())
    return removed, added


def _fmt_label(lbl: Tuple[Any, ...]) -> Dict[str, Any]:
    return {
        "layer": lbl[0],
        "x": lbl[1],
        "y": lbl[2],
        "angle": lbl[3],
        "mirror": lbl[4],
        "text": lbl[5],
    }


def _fmt_via(v: Tuple[Any, ...]) -> Dict[str, Any]:
    return {
        "net": v[0],
        "x": v[1],
        "y": v[2],
        "hole_mil": v[3],
        "via_mil": v[4],
        "via_type": v[5],
        "start_layer": v[6],
        "end_layer": v[7],
    }


def compare_sl(
    s_var: str,
    l_var: str,
    s_pcb: Dict[str, Any],
    l_pcb: Dict[str, Any],
    s_sch: Optional[Dict[str, Any]] = None,
    l_sch: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    issues: List[str] = []

    rem_lines, add_lines = _multiset_diff(s_pcb["copper_lines"], l_pcb["copper_lines"])
    copper_lines_same = not rem_lines and not add_lines
    copper_arcs_same = s_pcb["copper_arcs"] == l_pcb["copper_arcs"]
    copper_other_same = s_pcb["copper_other"] == l_pcb["copper_other"]
    copper_same = copper_lines_same and copper_arcs_same and copper_other_same

    rem_vias, add_vias = _multiset_diff(s_pcb["vias"], l_pcb["vias"])
    vias_same = not rem_vias and not add_vias

    outline_same = s_pcb["outline"] == l_pcb["outline"]
    layout_diffs = _diff_layout(s_pcb["layout"], l_pcb["layout"])
    layout_same = len(layout_diffs) == 0

    s_pn, l_pn = s_pcb["pad_nets"], l_pcb["pad_nets"]
    pad_net_diffs = {
        p: {"s": s_pn.get(p), "l": l_pn.get(p)}
        for p in sorted(set(s_pn) | set(l_pn))
        if s_pn.get(p) != l_pn.get(p)
    }
    pad_nets_same = len(pad_net_diffs) == 0

    if not copper_lines_same:
        issues.append(f"{s_var}/{l_var} 铜线不一致（删 {len(rem_lines)} 段，增 {len(add_lines)} 段）")
    if not copper_arcs_same:
        issues.append(f"{s_var}/{l_var} 铜层圆弧不一致")
    if not copper_other_same:
        issues.append(f"{s_var}/{l_var} 其他铜层图元（POLY/POUR/FILL/FREE_PAD）不一致")
    if not vias_same:
        issues.append(f"{s_var}/{l_var} 过孔不一致（删 {len(rem_vias)} 个，增 {len(add_vias)} 个）")
    if not outline_same:
        issues.append(f"{s_var}/{l_var} 板框外形不一致")
    if not layout_same:
        issues.append(f"{s_var}/{l_var} 器件布局或封装不一致: {sorted(layout_diffs.keys())}")
    if not pad_nets_same:
        issues.append(f"{s_var}/{l_var} PAD_NET 不一致: {pad_net_diffs}")

    s_vals = {r: c["value"] for r, c in sorted(s_pcb["components"].items())}
    l_vals = {r: c["value"] for r, c in sorted(l_pcb["components"].items())}
    value_diffs = {
        r: {"s": s_vals.get(r), "l": l_vals.get(r)}
        for r in sorted(set(s_vals) | set(l_vals))
        if s_vals.get(r) != l_vals.get(r)
    }
    r5_s_ohms = parse_ohms(s_vals.get("R5"))
    r5_l_ohms = parse_ohms(l_vals.get("R5"))
    r5_ok = (
        r5_s_ohms is not None
        and r5_l_ohms is not None
        and abs(r5_s_ohms - EXPECTED_R5_OHMS["S"]) <= OHM_TOL
        and abs(r5_l_ohms - EXPECTED_R5_OHMS["L"]) <= OHM_TOL
    )
    if not r5_ok:
        issues.append(
            f"{s_var}/{l_var} R5 Value 非预期 3.30k -> 15.0k: "
            f"S={s_vals.get('R5')!r} ({r5_s_ohms}), L={l_vals.get('R5')!r} ({r5_l_ohms})"
        )
    other_val_diffs = {k: v for k, v in value_diffs.items() if k != "R5"}
    if other_val_diffs:
        issues.append(f"{s_var}/{l_var} 存在 R5 以外的 Value 差异: {other_val_diffs}")

    sch_value_diffs: Dict[str, Any] = {}
    if s_sch and l_sch and s_sch.get("components") and l_sch.get("components"):
        sc, lc = s_sch["components"], l_sch["components"]
        for r in sorted(set(sc) | set(lc)):
            sv = sc.get(r, {}).get("value")
            lv = lc.get(r, {}).get("value")
            if sv != lv:
                sch_value_diffs[r] = {"s": sv, "l": lv}
        other_sch = {k: v for k, v in sch_value_diffs.items() if k != "R5"}
        if other_sch:
            issues.append(f"{s_var}/{l_var} SCH 存在 R5 以外的 Value 差异: {other_sch}")

    rem_lbl, add_lbl = _multiset_diff(s_pcb["labels"], l_pcb["labels"])

    return {
        "pair": f"{s_var} vs {l_var}",
        "ok": len(issues) == 0,
        "copper_identical": copper_same,
        "copper_lines_identical": copper_lines_same,
        "copper_arcs_identical": copper_arcs_same,
        "copper_other_identical": copper_other_same,
        "copper_line_count_s": len(s_pcb["copper_lines"]),
        "copper_line_count_l": len(l_pcb["copper_lines"]),
        "copper_line_total_length_mil_s": round(sum(line_len(ln) for ln in s_pcb["copper_lines"]), 3),
        "copper_line_total_length_mil_l": round(sum(line_len(ln) for ln in l_pcb["copper_lines"]), 3),
        "copper_diff": _summarize_line_diff(rem_lines, add_lines),
        "vias_identical": vias_same,
        "via_count_s": len(s_pcb["vias"]),
        "via_count_l": len(l_pcb["vias"]),
        "outline_identical": outline_same,
        "outline_bbox_s": s_pcb.get("outline_bbox"),
        "outline_bbox_l": l_pcb.get("outline_bbox"),
        "layout_identical": layout_same,
        "layout_diffs": layout_diffs,
        "pad_nets_identical": pad_nets_same,
        "pad_net_diffs": pad_net_diffs,
        "r5_value_s": s_vals.get("R5"),
        "r5_value_l": l_vals.get("R5"),
        "r5_ohms_s": r5_s_ohms,
        "r5_ohms_l": r5_l_ohms,
        "value_diffs": value_diffs,
        "sch_value_diffs": sch_value_diffs,
        "label_diffs": {
            "removed_count": len(rem_lbl),
            "added_count": len(add_lbl),
            "removed": [_fmt_label(x) for x in rem_lbl[:SAMPLE_LIMIT]],
            "added": [_fmt_label(x) for x in add_lbl[:SAMPLE_LIMIT]],
            "note": "S/L 丝印板别文本差异仅作记录，不作为失败条件",
        },
        "issues": issues,
    }


def compare_ab(
    a_var: str,
    b_var: str,
    a_pcb: Dict[str, Any],
    b_pcb: Dict[str, Any],
) -> Dict[str, Any]:
    issues: List[str] = []

    layout_diffs = _diff_layout(a_pcb["layout"], b_pcb["layout"])
    layout_same = len(layout_diffs) == 0
    outline_same = a_pcb["outline"] == b_pcb["outline"]
    if not layout_same:
        issues.append(f"{a_var}/{b_var} 布局或封装发生变化: {sorted(layout_diffs.keys())}")
    if not outline_same:
        issues.append(f"{a_var}/{b_var} 板框外形发生变化")

    a_pn, b_pn = a_pcb["pad_nets"], b_pcb["pad_nets"]
    changed_pins = sorted(p for p in set(a_pn) | set(b_pn) if a_pn.get(p) != b_pn.get(p))
    pin_net_changes = {p: {"a": a_pn.get(p), "b": b_pn.get(p)} for p in changed_pins}
    if changed_pins != ["R1.2", "R2.2"]:
        issues.append(f"{a_var}/{b_var} 预期仅 R1.2、R2.2 改网，实际变化引脚: {changed_pins}")

    rem_lines, add_lines = _multiset_diff(a_pcb["copper_lines"], b_pcb["copper_lines"])
    bad_line_nets = sorted({ln[1] for ln in (rem_lines + add_lines) if ln[1] not in ALLOWED_AB_COPPER_NETS})
    if bad_line_nets:
        issues.append(f"{a_var}/{b_var} 存在非 3V3/GND 铜线变化: {bad_line_nets}")
    if not rem_lines and not add_lines:
        issues.append(f"{a_var}/{b_var} 未检测到铜线差异")

    copper_arcs_same = a_pcb["copper_arcs"] == b_pcb["copper_arcs"]
    copper_other_same = a_pcb["copper_other"] == b_pcb["copper_other"]
    if not copper_arcs_same:
        issues.append(f"{a_var}/{b_var} 铜层圆弧发生变化")
    if not copper_other_same:
        issues.append(f"{a_var}/{b_var} 其他铜层图元（POLY/POUR/FILL/FREE_PAD）发生变化")

    rem_vias, add_vias = _multiset_diff(a_pcb["vias"], b_pcb["vias"])
    bad_via_nets = sorted({v[0] for v in (rem_vias + add_vias) if v[0] not in ALLOWED_AB_COPPER_NETS})
    if bad_via_nets:
        issues.append(f"{a_var}/{b_var} 存在非 3V3/GND 过孔变化: {bad_via_nets}")

    # 统计同坐标仅网络切换的过孔（如 R1.2/R2.2 换孔或改网）
    rem_via_by_geom: Dict[Tuple[Any, ...], List[Tuple[Any, ...]]] = collections.defaultdict(list)
    add_via_by_geom: Dict[Tuple[Any, ...], List[Tuple[Any, ...]]] = collections.defaultdict(list)
    for v in rem_vias:
        rem_via_by_geom[v[1:]].append(v)
    for v in add_vias:
        add_via_by_geom[v[1:]].append(v)
    via_net_swaps: List[Dict[str, Any]] = []
    for geom_key in sorted(set(rem_via_by_geom) & set(add_via_by_geom)):
        for rv, av in zip(rem_via_by_geom[geom_key], add_via_by_geom[geom_key]):
            via_net_swaps.append({"x": rv[1], "y": rv[2], "hole_mil": rv[3], "via_mil": rv[4], "a_net": rv[0], "b_net": av[0]})

    a_vals = {r: c["value"] for r, c in sorted(a_pcb["components"].items())}
    b_vals = {r: c["value"] for r, c in sorted(b_pcb["components"].items())}
    value_diffs = {
        r: {"a": a_vals.get(r), "b": b_vals.get(r)}
        for r in sorted(set(a_vals) | set(b_vals))
        if a_vals.get(r) != b_vals.get(r)
    }
    if value_diffs:
        issues.append(f"{a_var}/{b_var} 存在器件 Value 差异: {value_diffs}")

    rem_lbl, add_lbl = _multiset_diff(a_pcb["labels"], b_pcb["labels"])
    label_changed = bool(rem_lbl or add_lbl)
    if not label_changed:
        issues.append(f"{a_var}/{b_var} 未检测到板别丝印标注差异")

    return {
        "pair": f"{a_var} vs {b_var}",
        "ok": len(issues) == 0,
        "layout_identical": layout_same,
        "layout_diffs": layout_diffs,
        "outline_identical": outline_same,
        "changed_pins": changed_pins,
        "pin_net_changes": pin_net_changes,
        "copper_arcs_identical": copper_arcs_same,
        "copper_other_identical": copper_other_same,
        "copper_diff": _summarize_line_diff(rem_lines, add_lines),
        "vias_diff": {
            "removed_count": len(rem_vias),
            "added_count": len(add_vias),
            "net_swaps": via_net_swaps,
            "removed_samples": [_fmt_via(v) for v in rem_vias[:SAMPLE_LIMIT]],
            "added_samples": [_fmt_via(v) for v in add_vias[:SAMPLE_LIMIT]],
        },
        "value_diffs": value_diffs,
        "label_diffs": {
            "changed": label_changed,
            "removed_count": len(rem_lbl),
            "added_count": len(add_lbl),
            "removed": [_fmt_label(x) for x in rem_lbl[:SAMPLE_LIMIT]],
            "added": [_fmt_label(x) for x in add_lbl[:SAMPLE_LIMIT]],
        },
        "issues": issues,
    }

def verify_family(root: Path) -> Dict[str, Any]:
    report: Dict[str, Any] = {
        "schema": "tracekey.verify_family.v1",
        "root": str(root),
        "ok": False,
        "variants": {},
        "comparisons": {
            "sl": [],
            "ab": [],
        },
        "warnings": [],
        "errors": [],
    }

    if not root.exists():
        report["errors"].append(f"根目录不存在: {root}")
        return report
    if not root.is_dir():
        report["errors"].append(f"根目录不是文件夹: {root}")
        return report

    try:
        projects = locate_projects(root)
    except ValueError as exc:
        report["errors"].append(str(exc))
        return report

    missing = [f"TraceKey-{v}.eprj3" for v in VARIANTS if v not in projects]
    if missing:
        report["errors"].append(f"缺少工程文件: {missing}")

    parsed_pcbs: Dict[str, Dict[str, Any]] = {}
    parsed_schs: Dict[str, Dict[str, Any]] = {}

    for var in VARIANTS:
        eprj = projects.get(var)
        if eprj is None:
            continue
        pdir = eprj.parent
        pcb_path = pdir / "pcb" / "PCB1.epcb2"
        sch_path = pdir / "sch" / "Schematic1" / "P1.esch2"
        v_issues: List[str] = []
        v_warnings: List[str] = []

        if not pcb_path.is_file():
            v_issues.append(f"缺少 PCB 文件: {pcb_path}")
            report["variants"][var] = {
                "ok": False,
                "eprj3": str(eprj),
                "pcb_file": str(pcb_path),
                "sch_file": str(sch_path),
                "issues": v_issues,
                "warnings": v_warnings,
            }
            continue

        pcb = parse_pcb(pcb_path)
        parsed_pcbs[var] = pcb
        v_issues.extend(pcb.get("parse_errors", []))
        if pcb.get("duplicate_designators"):
            v_issues.append(f"PCB 存在重复位号: {pcb['duplicate_designators']}")
        if pcb.get("missing_attrs"):
            v_issues.append(f"PCB COMPONENT 缺少必要 ATTR: {pcb['missing_attrs']}")

        exp_nets = expected_pin_nets(var)
        actual_nets = pcb.get("pad_nets", {})
        net_mismatches = {
            pin: {"expected": exp, "actual": actual_nets.get(pin)}
            for pin, exp in sorted(exp_nets.items())
            if actual_nets.get(pin) != exp
        }
        extra_pins = sorted(p for p in actual_nets if p not in exp_nets)
        if net_mismatches:
            v_issues.append(f"PCB PAD_NET 与预期网表不一致: {net_mismatches}")
        if extra_pins:
            v_issues.append(f"PCB 存在预期外引脚: {extra_pins}")

        sku_kind = var.split("-", 1)[1]
        r5_comp = pcb.get("components", {}).get("R5", {})
        r5_val = r5_comp.get("value", "")
        r5_ohms = parse_ohms(r5_val)
        exp_r5 = EXPECTED_R5_OHMS[sku_kind]
        if r5_ohms is None or abs(r5_ohms - exp_r5) > OHM_TOL:
            v_issues.append(f"PCB R5 Value={r5_val!r} ({r5_ohms}Ω) 与 {sku_kind} 版预期 {exp_r5:g}Ω 不符")

        sch_info: Dict[str, Any] = {
            "file": str(sch_path),
            "exists": sch_path.is_file(),
            "netlist_checked": False,
        }
        if not sch_path.is_file():
            v_issues.append(f"缺少 SCH 文件: {sch_path}")
        else:
            sch = parse_sch(sch_path)
            parsed_schs[var] = sch
            sch_info.update({
                "parse_errors": sch.get("parse_errors", []),
                "page_count": sch.get("page_count", 0),
                "component_count": len(sch.get("components", {})),
                "pin_count": len(sch.get("pin_nets", {})),
                "duplicate_designators": sch.get("duplicate_designators", []),
                "missing_symbol_components": sch.get("missing_symbol_components", []),
                "net_conflicts": sch.get("net_conflicts", []),
                "text_count": len(sch.get("texts", [])),
            })
            if sch.get("parse_errors"):
                v_issues.extend(sch["parse_errors"])
            if sch.get("duplicate_designators"):
                v_issues.append(f"SCH 存在重复位号: {sch['duplicate_designators']}")
            if sch.get("net_conflicts"):
                v_issues.append(f"SCH 存在网络名冲突: {sch['net_conflicts']}")
            sch_r5_val = sch.get("components", {}).get("R5", {}).get("value")
            if sch_r5_val:
                sch_r5_ohms = parse_ohms(sch_r5_val)
                sch_info["r5_value"] = sch_r5_val
                sch_info["r5_ohms"] = sch_r5_ohms
                if sch_r5_ohms is None or abs(sch_r5_ohms - exp_r5) > OHM_TOL:
                    v_issues.append(f"SCH R5 Value={sch_r5_val!r} ({sch_r5_ohms}Ω) 与 {sku_kind} 版预期 {exp_r5:g}Ω 不符")
            if sch.get("pin_nets"):
                sch_info["netlist_checked"] = True
                sch_mismatches = {
                    pin: {"expected": exp, "actual": sch["pin_nets"].get(pin)}
                    for pin, exp in sorted(exp_nets.items())
                    if sch["pin_nets"].get(pin) != exp
                }
                sch_extra = sorted(p for p in sch["pin_nets"] if p not in exp_nets)
                sch_info["net_mismatches"] = sch_mismatches
                sch_info["extra_pins"] = sch_extra
                if sch_mismatches:
                    v_issues.append(f"SCH 原理图网表与预期不一致: {sch_mismatches}")
                if sch_extra:
                    v_issues.append(f"SCH 存在预期外引脚: {sch_extra}")
            else:
                w = f"{var}: P1.esch2 未提取到器件引脚网络（未完成 SCH 网表交叉核对，请核查是否为空页或符号缺失）"
                v_warnings.append(w)
                report["warnings"].append(w)

        comp_summary = {
            ref: {
                "value": c["value"],
                "footprint": c["footprint"],
                "layer": c["layer"],
                "x": c["x"],
                "y": c["y"],
                "angle": c["angle"],
            }
            for ref, c in sorted(pcb.get("components", {}).items())
        }

        report["variants"][var] = {
            "ok": len(v_issues) == 0,
            "eprj3": str(eprj),
            "pcb_file": str(pcb_path),
            "pcb_component_count": len(pcb.get("components", {})),
            "pcb_pad_net_count": len(actual_nets),
            "pcb_copper_line_count": len(pcb.get("copper_lines", [])),
            "pcb_copper_line_total_length_mil": round(sum(line_len(ln) for ln in pcb.get("copper_lines", [])), 3),
            "pcb_copper_arc_count": len(pcb.get("copper_arcs", [])),
            "pcb_copper_other_count": len(pcb.get("copper_other", [])),
            "pcb_via_count": len(pcb.get("vias", [])),
            "pcb_label_count": len(pcb.get("labels", [])),
            "pcb_outline_bbox": pcb.get("outline_bbox"),
            "pcb_r5_value": r5_val,
            "pcb_r5_ohms": r5_ohms,
            "pcb_components": comp_summary,
            "pcb_net_mismatches": net_mismatches,
            "pcb_extra_pins": extra_pins,
            "sch": sch_info,
            "warnings": v_warnings,
            "issues": v_issues,
        }

    for s_v, l_v in (("A-S", "A-L"), ("B-S", "B-L")):
        if s_v in parsed_pcbs and l_v in parsed_pcbs:
            report["comparisons"]["sl"].append(
                compare_sl(s_v, l_v, parsed_pcbs[s_v], parsed_pcbs[l_v], parsed_schs.get(s_v), parsed_schs.get(l_v))
            )

    for a_v, b_v in (("A-S", "B-S"), ("A-L", "B-L")):
        if a_v in parsed_pcbs and b_v in parsed_pcbs:
            report["comparisons"]["ab"].append(
                compare_ab(a_v, b_v, parsed_pcbs[a_v], parsed_pcbs[b_v])
            )

    report["ok"] = (
        not report["errors"]
        and len(report["variants"]) == len(VARIANTS)
        and all(v["ok"] for v in report["variants"].values())
        and len(report["comparisons"]["sl"]) == 2
        and all(c["ok"] for c in report["comparisons"]["sl"])
        and len(report["comparisons"]["ab"]) == 2
        and all(c["ok"] for c in report["comparisons"]["ab"])
    )
    return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="TraceKey 四版本工程家族独立核查脚本（纯标准库）")
    parser.add_argument("root", help="工程家族根目录（递归查找 TraceKey-{A-S,A-L,B-S,B-L}.eprj3）")
    parser.add_argument("--json-out", help="可选：同时将 JSON 报告写入指定路径")
    args = parser.parse_args(argv)

    report = verify_family(Path(args.root))
    out = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(out + "\n", encoding="utf-8")
    print(out)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
