"""Independent RS-274X Gerber & Excellon Drill parser/auditor (pure stdlib)."""
from __future__ import annotations

import hashlib
import json
import math
import pathlib
import re
import zipfile
from typing import Any, Dict, List, Optional, Tuple


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def decode_text(raw: bytes) -> str:
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gb18030", errors="replace")


def _decode_gerber_coord(raw: str, int_digits: int, dec_digits: int, zero_omission: str) -> float:
    sign = -1.0 if raw.startswith("-") else 1.0
    digits = raw.lstrip("+-")
    if "." in digits:
        return sign * float(digits)
    total = int_digits + dec_digits
    digits = digits.ljust(total, "0") if zero_omission == "T" else digits.zfill(total)
    return sign * (int(digits) / (10 ** dec_digits))


def _parse_aperture_width_mm(shape: str, params_str: str, unit_scale: float) -> Tuple[Optional[float], str]:
    parts = [p for p in re.split(r"[Xx,]", params_str) if p] if params_str else []
    nums: List[float] = []
    for p in parts:
        try:
            nums.append(float(p) * unit_scale)
        except ValueError:
            pass
    if shape == "C" and nums:
        return nums[0], f"C,{nums[0]:.4f}"
    if shape in ("R", "O") and len(nums) >= 2:
        return min(nums[0], nums[1]), f"{shape},{nums[0]:.4f}x{nums[1]:.4f}"
    if shape == "P" and nums:
        return nums[0], f"P,{nums[0]:.4f}"
    if nums:
        return nums[0], f"{shape}," + "x".join(f"{x:.4f}" for x in nums[:4])
    return None, shape


def classify_gerber_layer(filename: str, g04_layer: str = "") -> str:
    low = pathlib.PurePosixPath(filename.replace("\\", "/")).name.lower()
    g04 = g04_layer.lower()
    if low.endswith(".drl") or ("drill" in low and not low.endswith(".gdd")):
        if "npth" in low:
            return "drill_npth"
        if "via" in low:
            return "drill_via"
        return "drill_pth"
    if low.endswith(".gtl") or "toplayer" in g04 or "top_layer" in low:
        return "copper_top"
    if low.endswith(".gbl") or "bottomlayer" in g04 or "bottom_layer" in low:
        return "copper_bottom"
    if re.search(r"\.g[2-9]l$|\.gl[2-9]$", low) or "inner" in g04:
        return "copper_inner"
    if low.endswith(".gko") or low.endswith(".gm1") or "boardoutline" in g04:
        return "outline"
    if low.endswith(".gto") or "topsilkscreen" in g04:
        return "silk_top"
    if low.endswith(".gbo") or "bottomsilkscreen" in g04:
        return "silk_bottom"
    if low.endswith(".gts") or low.endswith(".gbs"):
        return "soldermask"
    if low.endswith(".gtp") or low.endswith(".gbp"):
        return "pastemask"
    if low.endswith(".gdd"):
        return "drill_drawing"
    if low.endswith(".gdl"):
        return "document"
    return "other"


def parse_gerber(text: str, filename: str = "", angle_tol_deg: float = 0.5) -> Dict[str, Any]:
    int_x, dec_x, int_y, dec_y = 4, 5, 4, 5
    zero_omission, coord_mode = "L", "A"
    unit_scale, unit_name, has_fs = 1.0, "mm", False
    apertures: Dict[str, Dict[str, Any]] = {}
    g04_layer = ""
    object_configs: List[str] = []
    copper_areas_declared: Optional[int] = None

    interp, in_region, polarity = "G01", False, "D"
    cur_ap: Optional[str] = None
    cur_x, cur_y, has_pos = 0.0, 0.0, False
    in_teardrop = False

    track_segments: List[Dict[str, Any]] = []
    teardrop_segments: List[Dict[str, Any]] = []
    non_45_segments: List[Dict[str, Any]] = []
    track_arcs: List[Dict[str, Any]] = []
    teardrop_arcs: List[Dict[str, Any]] = []
    region_arcs: List[Dict[str, Any]] = []
    flashes: List[Dict[str, Any]] = []
    region_count = 0
    zero_length_draws = 0
    unsupported: List[str] = []

    min_x, min_y = float("inf"), float("inf")
    max_x, max_y = float("-inf"), float("-inf")

    def touch(x: float, y: float) -> None:
        nonlocal min_x, min_y, max_x, max_y
        min_x, min_y = min(min_x, x), min(min_y, y)
        max_x, max_y = max(max_x, x), max(max_y, y)

    raw_clean = text.replace("\r\n", "\n").replace("\r", "\n")
    tokens: List[Tuple[str, str]] = []
    pos, n = 0, len(raw_clean)
    while pos < n:
        ch = raw_clean[pos]
        if ch in " \t\n":
            pos += 1
            continue
        if ch == "%":
            end = raw_clean.find("%", pos + 1)
            if end == -1:
                unsupported.append("unterminated_extended_command")
                break
            tokens.append(("EXT", raw_clean[pos + 1:end].strip()))
            pos = end + 1
        else:
            end = raw_clean.find("*", pos)
            if end == -1:
                rem = raw_clean[pos:].strip()
                if rem:
                    tokens.append(("CMD", rem))
                break
            cmd = raw_clean[pos:end].strip()
            if cmd:
                tokens.append(("CMD", cmd))
            pos = end + 1

    ap_re = re.compile(r"^ADD(\d+)([A-Za-z_][A-Za-z0-9_]*)(?:,(.*))?$")
    fs_re = re.compile(r"^FS([LT])([AI])X(\d)(\d)Y(\d)(\d)$")
    coord_re = re.compile(r"([XYIJ])([+-]?\d+(?:\.\d+)?)")
    dcode_re = re.compile(r"D(\d+)$")

    for kind, body in tokens:
        if kind == "EXT":
            if body.startswith("AM"):
                continue
            for sub in [s.strip() for s in body.split("*") if s.strip()]:
                m_fs = fs_re.match(sub)
                if m_fs:
                    zero_omission, coord_mode = m_fs.group(1), m_fs.group(2)
                    int_x, dec_x = int(m_fs.group(3)), int(m_fs.group(4))
                    int_y, dec_y = int(m_fs.group(5)), int(m_fs.group(6))
                    has_fs = True
                    continue
                if sub == "MOMM":
                    unit_scale, unit_name = 1.0, "mm"
                    continue
                if sub == "MOIN":
                    unit_scale, unit_name = 25.4, "inch"
                    continue
                if sub == "LPD":
                    polarity = "D"
                    continue
                if sub == "LPC":
                    polarity = "C"
                    continue
                m_ap = ap_re.match(sub)
                if m_ap:
                    ap_id = "D" + m_ap.group(1)
                    w_mm, spec = _parse_aperture_width_mm(m_ap.group(2), m_ap.group(3) or "", unit_scale)
                    apertures[ap_id] = {"shape": m_ap.group(2), "width_mm": w_mm, "spec": spec}
                    continue
                if sub.startswith(("SR", "LM", "LR", "LS")):
                    unsupported.append(f"gerber_transform:{sub[:16]}")
            continue

        cmd = body.strip()
        if not cmd:
            continue
        if cmd.startswith("G04"):
            comment = cmd[3:].strip()
            low_c = comment.lower()
            if low_c.startswith("layer:"):
                g04_layer = comment.split(":", 1)[1].strip()
            elif low_c.startswith("object configs:"):
                object_configs = [x.strip() for x in comment.split(":", 1)[1].split(",") if x.strip()]
            elif low_c.startswith("copper areas:"):
                try:
                    copper_areas_declared = int(comment.split(":", 1)[1].strip())
                except ValueError:
                    pass
            elif "teardrop start" in low_c:
                in_teardrop = True
            elif "teardrop end" in low_c:
                in_teardrop = False
            continue

        if cmd in ("M02", "M00"):
            break
        if cmd == "G36":
            in_region = True
            region_count += 1
            continue
        if cmd == "G37":
            in_region = False
            continue
        if cmd in ("G74", "G75"):
            continue
        if cmd == "G70":
            unit_scale, unit_name = 25.4, "inch"
            continue
        if cmd == "G71":
            unit_scale, unit_name = 1.0, "mm"
            continue
        if cmd == "G90":
            coord_mode = "A"
            continue
        if cmd == "G91":
            coord_mode = "I"
            continue

        work = cmd
        while work.startswith("G") and len(work) >= 3 and work[1:3].isdigit():
            gcode = work[:3]
            if gcode in ("G01", "G02", "G03"):
                interp = gcode
            elif gcode not in ("G54", "G74", "G75"):
                unsupported.append(f"gcode:{gcode}")
            work = work[3:]
        if not work:
            continue
        if re.fullmatch(r"D\d+", work) and int(work[1:]) >= 10:
            cur_ap = work
            continue

        d_op: Optional[str] = None
        m_d = dcode_re.search(work)
        if m_d:
            dnum = int(m_d.group(1))
            if dnum in (1, 2, 3):
                d_op = f"D0{dnum}"
                work = work[:m_d.start()]
            elif dnum >= 10:
                cur_ap = f"D{dnum}"
                work = work[:m_d.start()]

        coords = {m.group(1): m.group(2) for m in coord_re.finditer(work)}
        if not coords and d_op is None:
            continue
        nx, ny = cur_x, cur_y
        if "X" in coords:
            vx = _decode_gerber_coord(coords["X"], int_x, dec_x, zero_omission) * unit_scale
            nx = (cur_x + vx) if coord_mode == "I" else vx
        if "Y" in coords:
            vy = _decode_gerber_coord(coords["Y"], int_y, dec_y, zero_omission) * unit_scale
            ny = (cur_y + vy) if coord_mode == "I" else vy

        if d_op == "D02":
            cur_x, cur_y, has_pos = nx, ny, True
            continue
        if d_op == "D03":
            cur_x, cur_y, has_pos = nx, ny, True
            touch(nx, ny)
            ap = apertures.get(cur_ap or "", {})
            flashes.append({
                "x": round(nx, 5), "y": round(ny, 5), "ap": cur_ap,
                "spec": ap.get("spec", str(cur_ap)), "width_mm": ap.get("width_mm"), "polarity": polarity,
            })
            continue
        if d_op == "D01":
            if not has_pos:
                cur_x, cur_y, has_pos = nx, ny, True
                continue
            x1, y1, x2, y2 = cur_x, cur_y, nx, ny
            cur_x, cur_y = nx, ny
            touch(x1, y1)
            touch(x2, y2)
            ap = apertures.get(cur_ap or "", {})
            w_mm = ap.get("width_mm")

            if interp in ("G02", "G03"):
                rec = {
                    "mode": interp, "x1": round(x1, 4), "y1": round(y1, 4),
                    "x2": round(x2, 4), "y2": round(y2, 4),
                    "width_mm": round(w_mm, 4) if w_mm is not None else None,
                    "in_region": in_region, "in_teardrop": in_teardrop,
                }
                if in_region:
                    region_arcs.append(rec)
                elif in_teardrop:
                    teardrop_arcs.append(rec)
                else:
                    track_arcs.append(rec)
                continue

            if in_region or polarity != "D":
                continue
            dx, dy = x2 - x1, y2 - y1
            length = math.hypot(dx, dy)
            if length < 1e-6:
                zero_length_draws += 1
                continue
            angle = math.degrees(math.atan2(dy, dx)) % 180.0
            rem45 = angle % 45.0
            dev45 = min(rem45, 45.0 - rem45)
            seg = {
                "x1": round(x1, 4), "y1": round(y1, 4), "x2": round(x2, 4), "y2": round(y2, 4),
                "length_mm": round(length, 4),
                "width_mm": round(w_mm, 4) if w_mm is not None else None,
                "angle_deg": round(angle, 3), "dev45_deg": round(dev45, 3),
            }
            if in_teardrop:
                teardrop_segments.append(seg)
            else:
                track_segments.append(seg)
                if dev45 > angle_tol_deg:
                    non_45_segments.append(seg)

    role = classify_gerber_layer(filename, g04_layer)
    widths = sorted({s["width_mm"] for s in track_segments if s["width_mm"] is not None})
    canon_segs = sorted(
        (
            min((round(s["x1"], 3), round(s["y1"], 3)), (round(s["x2"], 3), round(s["y2"], 3))),
            max((round(s["x1"], 3), round(s["y1"], 3)), (round(s["x2"], 3), round(s["y2"], 3))),
            round(s["width_mm"] or 0.0, 3),
        )
        for s in track_segments
    )
    canon_flashes = sorted((round(f["x"], 3), round(f["y"], 3), f["spec"], f["polarity"]) for f in flashes)
    canon_arcs = sorted(
        (a["mode"], round(a["x1"], 3), round(a["y1"], 3), round(a["x2"], 3), round(a["y2"], 3), round(a["width_mm"] or 0.0, 3))
        for a in track_arcs
    )
    geom_sig = sha256_bytes(json.dumps({"segs": canon_segs, "flashes": canon_flashes, "arcs": canon_arcs}, separators=(",", ":")).encode())
    bbox = None
    if min_x <= max_x and min_y <= max_y:
        bbox = {
            "min_x_mm": round(min_x, 4), "min_y_mm": round(min_y, 4),
            "max_x_mm": round(max_x, 4), "max_y_mm": round(max_y, 4),
            "width_mm": round(max_x - min_x, 4), "height_mm": round(max_y - min_y, 4),
        }

    return {
        "file": filename, "layer_role": role, "g04_layer": g04_layer,
        "unit": unit_name, "has_format_spec": has_fs,
        "object_configs": object_configs, "copper_areas_declared": copper_areas_declared,
        "track_segment_count": len(track_segments),
        "track_total_length_mm": round(sum(s["length_mm"] for s in track_segments), 4),
        "track_widths_mm": widths,
        "track_widths_mil": [round(w / 0.0254, 2) for w in widths],
        "track_arc_count": len(track_arcs),
        "teardrop_segment_count": len(teardrop_segments),
        "teardrop_arc_count": len(teardrop_arcs),
        "region_count": region_count, "region_arc_count": len(region_arcs),
        "flash_count": len(flashes), "zero_length_draws": zero_length_draws,
        "non_45_count": len(non_45_segments),
        "non_45_samples": non_45_segments[:15],
        "track_arc_samples": track_arcs[:15],
        "bbox": bbox, "geom_signature": geom_sig,
        "unsupported": sorted(set(unsupported)),
    }


def parse_excellon(text: str, filename: str = "") -> Dict[str, Any]:
    unit_scale, unit_name, zero_mode = 1.0, "mm", "LZ"
    int_d, dec_d = 4, 5
    tools: Dict[str, float] = {}
    cur_tool: Optional[str] = None
    hits: List[Dict[str, Any]] = []
    slots: List[Dict[str, Any]] = []
    in_header = False
    is_npth = "npth" in filename.lower()
    is_via = "via" in filename.lower()

    tool_def_re = re.compile(r"^(T\d+)C(\d+(?:\.\d+)?)$")
    tool_sel_re = re.compile(r"^(T\d+)$")
    coord_re = re.compile(r"^X([+-]?\d+(?:\.\d+)?)Y([+-]?\d+(?:\.\d+)?)$")
    slot_re = re.compile(r"^X([+-]?\d+(?:\.\d+)?)Y([+-]?\d+(?:\.\d+)?)G85X([+-]?\d+(?:\.\d+)?)Y([+-]?\d+(?:\.\d+)?)$")

    def dec_num(s: str) -> float:
        if "." in s:
            return float(s) * unit_scale
        return _decode_gerber_coord(s, int_d, dec_d, "L" if zero_mode == "LZ" else "T") * unit_scale

    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        if ln.startswith(";"):
            if "NON_PLATED" in ln.upper():
                is_npth = True
            continue
        if ln == "M48":
            in_header = True
            continue
        if ln == "%":
            in_header = False
            continue
        if ln.startswith(("METRIC", "INCH")):
            unit_scale, unit_name = (1.0, "mm") if ln.startswith("METRIC") else (25.4, "inch")
            if "TZ" in ln:
                zero_mode = "TZ"
            m_fmt = re.search(r"(0+)\.(0+)", ln)
            if m_fmt:
                int_d, dec_d = len(m_fmt.group(1)), len(m_fmt.group(2))
            continue
        m_td = tool_def_re.match(ln)
        if m_td:
            tools[m_td.group(1)] = round(float(m_td.group(2)) * unit_scale, 4)
            continue
        if in_header:
            continue
        if ln in ("M30", "M00"):
            break
        m_ts = tool_sel_re.match(ln)
        if m_ts:
            cur_tool = m_ts.group(1)
            continue
        m_sl = slot_re.match(ln)
        if m_sl:
            slots.append({
                "tool": cur_tool, "dia_mm": tools.get(cur_tool or ""),
                "x1": round(dec_num(m_sl.group(1)), 4), "y1": round(dec_num(m_sl.group(2)), 4),
                "x2": round(dec_num(m_sl.group(3)), 4), "y2": round(dec_num(m_sl.group(4)), 4),
            })
            continue
        m_xy = coord_re.match(ln)
        if m_xy:
            hits.append({
                "tool": cur_tool, "dia_mm": tools.get(cur_tool or ""),
                "x": round(dec_num(m_xy.group(1)), 4), "y": round(dec_num(m_xy.group(2)), 4),
            })

    canon_hits = sorted((round(h["x"], 3), round(h["y"], 3), round(h["dia_mm"] or 0.0, 3)) for h in hits)
    canon_slots = sorted(
        (round(s["x1"], 3), round(s["y1"], 3), round(s["x2"], 3), round(s["y2"], 3), round(s["dia_mm"] or 0.0, 3))
        for s in slots
    )
    sig = sha256_bytes(json.dumps({"hits": canon_hits, "slots": canon_slots}, separators=(",", ":")).encode())
    return {
        "file": filename, "plated": not is_npth, "is_via_file": is_via,
        "unit": unit_name, "tools_mm": tools, "hit_count": len(hits),
        "slot_count": len(slots), "hits": hits, "slots": slots, "drill_signature": sig,
    }


def check_j1_header_drills(all_pth_hits: List[Dict[str, Any]], expected_pins: int = 8, expected_pitch_mm: float = 2.54) -> Dict[str, Any]:
    cand = [h for h in all_pth_hits if (h.get("dia_mm") or 0.0) >= 0.55]
    if len(cand) < expected_pins:
        return {"found": False, "pass": False, "reason": f"PTH component holes ({len(cand)}) fewer than {expected_pins}"}

    best: Optional[Tuple[str, List[Dict[str, Any]]]] = None
    for axis in ("y", "x"):
        other = "x" if axis == "y" else "y"
        groups: List[List[Dict[str, Any]]] = []
        for h in sorted(cand, key=lambda item: (item[axis], item[other])):
            placed = False
            for g in groups:
                if abs(h[axis] - g[0][axis]) <= 0.08:
                    g.append(h)
                    placed = True
                    break
            if not placed:
                groups.append([h])
        for g in groups:
            if len(g) == expected_pins:
                best = (axis, sorted(g, key=lambda item: item[other]))
                break
        if best:
            break

    if not best:
        return {"found": False, "pass": False, "reason": f"No collinear {expected_pins}-pin PTH row found among {len(cand)} holes"}

    axis, holes = best
    other = "x" if axis == "y" else "y"
    pitches = [round(holes[i + 1][other] - holes[i][other], 4) for i in range(len(holes) - 1)]
    max_pitch_err = max(abs(p - expected_pitch_mm) for p in pitches)
    axis_spread = max(h[axis] for h in holes) - min(h[axis] for h in holes)
    dias = sorted({round(h["dia_mm"], 4) for h in holes if h.get("dia_mm") is not None})
    min_dia, max_dia = (min(dias), max(dias)) if dias else (0.0, 0.0)

    issues, warnings = [], []
    if max_pitch_err > 0.03:
        issues.append(f"Pitch error {max_pitch_err:.4f} mm exceeds 0.03 mm (pitches={pitches})")
    if axis_spread > 0.05:
        issues.append(f"Collinearity spread {axis_spread:.4f} mm exceeds 0.05 mm")
    if min_dia < 0.95:
        issues.append(f"Finished drill {min_dia:.4f} mm too tight for 0.64 mm square pin (diagonal 0.905 mm; need >= 0.95 mm)")
    elif max_dia > 1.25:
        warnings.append(f"Finished drill {max_dia:.4f} mm loose (> 1.25 mm) for 0.64 mm square pin")

    return {
        "found": True, "pass": len(issues) == 0,
        "orientation": "horizontal" if axis == "y" else "vertical",
        "pin_count": len(holes), "pitches_mm": pitches,
        "max_pitch_error_mm": round(max_pitch_err, 4),
        "collinearity_spread_mm": round(axis_spread, 4),
        "drill_diameters_mm": dias, "issues": issues, "warnings": warnings,
    }


def audit_gerber_package(
    path: pathlib.Path,
    angle_tol_deg: float = 0.5,
    check_j1_drill: bool = True,
    min_edge_clearance_mm: float = 0.25,
) -> Dict[str, Any]:
    files: Dict[str, bytes] = {}
    if path.is_dir():
        for f in sorted(path.rglob("*")):
            if f.is_file():
                files[f.relative_to(path).as_posix()] = f.read_bytes()
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            for name in sorted(z.namelist()):
                if not name.endswith("/"):
                    files[name] = z.read(name)
    else:
        raise ValueError(f"Gerber input is neither a directory nor a ZIP: {path}")

    file_hashes = {k: sha256_bytes(v) for k, v in sorted(files.items())}
    layers: Dict[str, Any] = {}
    drills: Dict[str, Any] = {}
    flying_probe: Optional[Dict[str, Any]] = None
    all_pth_hits: List[Dict[str, Any]] = []

    for name, raw in sorted(files.items()):
        low = name.lower()
        if low.endswith("flyingprobetesting.json"):
            try:
                flying_probe = json.loads(decode_text(raw))
            except Exception as exc:
                flying_probe = {"parse_error": str(exc)}
            continue
        if low.endswith((".txt", ".json", ".md", ".csv")):
            continue
        text = decode_text(raw)
        if low.endswith((".drl", ".xln")) or (";TYPE=" in text[:200] and "M48" in text[:400]):
            dres = parse_excellon(text, name)
            drills[name] = dres
            if dres["plated"] and not dres["is_via_file"]:
                all_pth_hits.extend(dres["hits"])
            continue
        if "%FS" in text[:2000] or "G04 " in text[:500]:
            layers[name] = parse_gerber(text, name, angle_tol_deg=angle_tol_deg)

    copper_layers = [v for v in layers.values() if v["layer_role"].startswith("copper_")]
    outline_layers = [v for v in layers.values() if v["layer_role"] == "outline"]
    silk_layers = [v for v in layers.values() if v["layer_role"].startswith("silk_")]

    total_tracks = sum(v["track_segment_count"] for v in copper_layers)
    total_track_arcs = sum(v["track_arc_count"] for v in copper_layers)
    total_region_arcs = sum(v["region_arc_count"] for v in copper_layers)
    total_td_arcs = sum(v["teardrop_arc_count"] for v in copper_layers)
    total_non_45 = sum(v["non_45_count"] for v in copper_layers)
    total_silk_arcs = sum(v["track_arc_count"] + v["region_arc_count"] for v in silk_layers)

    issues: List[str] = []
    warnings: List[str] = []
    if not copper_layers:
        issues.append("No copper Gerber layers (*.GTL/*.GBL) found")
    if total_tracks == 0:
        issues.append("Copper Gerber layers contain 0 routed track segments (possible missing-track export defect)")
    if total_track_arcs > 0:
        issues.append(f"Detected {total_track_arcs} circular arc draw(s) (G02/G03) on copper tracks (expected 0)")
    if total_non_45 > 0:
        issues.append(f"Detected {total_non_45} copper track segment(s) deviating from H/V/45 deg (> {angle_tol_deg} deg)")
    for cl in copper_layers:
        if cl["object_configs"] and "Track" not in cl["object_configs"]:
            issues.append(f"{cl['file']}: G04 Object Configs omits 'Track'")

    outline_bbox = outline_layers[0]["bbox"] if outline_layers and outline_layers[0].get("bbox") else None
    edge_check = None
    if outline_bbox:
        min_margin = float("inf")
        for cl in copper_layers:
            cb = cl.get("bbox")
            if not cb:
                continue
            min_margin = min(
                min_margin,
                cb["min_x_mm"] - outline_bbox["min_x_mm"],
                outline_bbox["max_x_mm"] - cb["max_x_mm"],
                cb["min_y_mm"] - outline_bbox["min_y_mm"],
                outline_bbox["max_y_mm"] - cb["max_y_mm"],
            )
        if min_margin < float("inf"):
            edge_check = {
                "board_width_mm": outline_bbox["width_mm"],
                "board_height_mm": outline_bbox["height_mm"],
                "copper_center_to_edge_min_mm": round(min_margin, 4),
                "note": "Center/endpoint bbox margin to board outline (half track/pad width not subtracted)",
            }
            if min_margin < min_edge_clearance_mm:
                warnings.append(f"Copper center margin to board outline {min_margin:.3f} mm (< {min_edge_clearance_mm} mm)")

    # A JLC via-only drill may repeat holes already present in the combined PTH drill.
    def hit_key(h):
        return (round(h['x'], 4), round(h['y'], 4), round(h['dia_mm'] or 0, 4))
    via_keys = {hit_key(h) for d in drills.values() if d['is_via_file'] and d['plated'] for h in d['hits']}
    pth_keys = {hit_key(h) for h in all_pth_hits}
    j1_check = check_j1_header_drills(all_pth_hits) if (check_j1_drill and drills) else None
    if j1_check and not j1_check["pass"]:
        issues.append(f"J1 1x8 drill check failed: {j1_check.get('reason') or '; '.join(j1_check.get('issues', []))}")

    copper_sig = sha256_bytes(json.dumps(
        {k: layers[k]["geom_signature"] for k in sorted(layers) if layers[k]["layer_role"].startswith("copper_")},
        separators=(",", ":"),
    ).encode())
    drill_sig = sha256_bytes(json.dumps(
        {k: drills[k]["drill_signature"] for k in sorted(drills)},
        separators=(",", ":"),
    ).encode())

    return {
        "pass": len(issues) == 0,
        "issues": issues,
        "warnings": warnings,
        "file_count": len(files),
        "file_names": sorted(files.keys()),
        "file_sha256": file_hashes,
        "summary": {
            "copper_layer_count": len(copper_layers),
            "total_copper_track_segments": total_tracks,
            "total_copper_track_arcs": total_track_arcs,
            "total_copper_teardrop_arcs": total_td_arcs,
            "total_copper_region_arcs": total_region_arcs,
            "total_copper_non_45_segments": total_non_45,
            "total_silk_arcs": total_silk_arcs,
            "total_pth_component_holes": len(pth_keys - via_keys),
            "total_via_holes": len(via_keys),
            "total_unique_plated_holes": len(pth_keys | via_keys),
            "copper_functional_signature": copper_sig,
            "drill_functional_signature": drill_sig,
        },
        "outline_and_edge": edge_check,
        "j1_drill_check": j1_check,
        "layers": layers,
        "drills": {k: {fk: fv for fk, fv in v.items() if fk not in ("hits", "slots")} for k, v in drills.items()},
        "has_flying_probe": flying_probe is not None and "parse_error" not in flying_probe,
        "_raw_layers": layers,
        "_raw_drills": drills,
        "_flying_probe": flying_probe,
    }
