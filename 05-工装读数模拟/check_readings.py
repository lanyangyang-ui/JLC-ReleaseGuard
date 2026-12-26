#!/usr/bin/env python3
"""
最终定型板读数判别工具（独立运行，仅依赖 Python 标准库；理论推导窗口，非实测证明）

适用规格：
  - J1（1x8, 2.54 mm）：1:GND, 2:3V3, 3:ID2, 4:ID1, 5:ID0, 6:SKU, 7:3V3, 8:GND
  - ID2..ID0：各 1.00 kΩ ±1% 铜线选接 3V3 或 GND（A=101, B=011）
  - SKU 分压：R4(上)=10.0 kΩ ±1%，R5(下)=3.30 kΩ ±1%(S) 或 15.0 kΩ ±1%(L)
  - 工装接口：R_pull=100 kΩ ±1%（PD/PU 可切换），R_in>=1 MΩ 对地，比值综合误差±0.01，护边±0.005
  - 推荐时序：PD(首次>=15ms / 复测>=40ms) -> PU(>=50ms)；供电电流窗 [0.80, 3.00] mA

重要声明：
  本工具仅按理论推导窗口对输入比例 r = Vmeas / VCC 做规则判定，不证明输入数据来源于实物实测，
  亦不覆盖直流电压比不可见缺陷（如 0Ω ID 阻、电容漏装/错容、冗余电源单脚虚焊、同电位邻脚连锡等）。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# =============================================================================
# 1. 最终定型规格参数与判定窗口（理论推导，非实测；独立内嵌，无外部文件依赖）
# =============================================================================

TOOL_VERSION = "1.0.0-final-3k3-15k"
PINS = ("ID2", "ID1", "ID0", "SKU")
ID_PINS = ("ID2", "ID1", "ID0")
BOARD_CODES: Dict[str, Tuple[str, str, str]] = {
    "A": ("1", "0", "1"),
    "B": ("0", "1", "1"),
}
CODE_TO_BOARD: Dict[Tuple[str, str, str], str] = {v: k for k, v in BOARD_CODES.items()}
VALID_VARIANTS = ("A-S", "A-L", "B-S", "B-L")

R_ID_NOM = 1_000.0
R4_TOP_NOM = 10_000.0
R5_S_NOM = 3_300.0
R5_L_NOM = 15_000.0
R_PULL_NOM = 100_000.0

ICC_MIN_MA = 0.80
ICC_MAX_MA = 3.00
PD_WAIT_FIRST_MIN_MS = 15.0
PD_WAIT_RETEST_MIN_MS = 40.0
PU_WAIT_MIN_MS = 50.0

FLOAT_EPS = 1e-9
DELTA_CONSISTENCY_TOL = 0.0015  # 允许 3 位小数四舍五入导致的 <=0.001 差异


@dataclass(frozen=True)
class BoxWindow:
    name: str
    pd_lo: float
    pd_hi: float
    pu_lo: float
    pu_hi: float
    dr_lo: float
    dr_hi: float

    def contains(self, pd: float, pu: float, dr: float) -> bool:
        return (
            (self.pd_lo - FLOAT_EPS <= pd <= self.pd_hi + FLOAT_EPS)
            and (self.pu_lo - FLOAT_EPS <= pu <= self.pu_hi + FLOAT_EPS)
            and (self.dr_lo - FLOAT_EPS <= dr <= self.dr_hi + FLOAT_EPS)
        )

    def margins(self, pd: float, pu: float, dr: float) -> Dict[str, float]:
        """返回各维度到最近窗口边界的有符号余量（>=0 在窗内，<0 表示越界距离）。"""
        return {
            "PD": min(pd - self.pd_lo, self.pd_hi - pd),
            "PU": min(pu - self.pu_lo, self.pu_hi - pu),
            "DELTA": min(dr - self.dr_lo, self.dr_hi - dr),
        }


# 可落地三维联合判定窗口（与 spec_final.md / windows.csv 一致）
PASS_WINDOWS: Dict[str, BoxWindow] = {
    "ID_0": BoxWindow("ID_0", 0.000, 0.015, 0.000, 0.026, -0.015, 0.026),
    "ID_1": BoxWindow("ID_1", 0.973, 1.000, 0.984, 1.000, -0.016, 0.027),
    "SKU_S": BoxWindow("SKU_S", 0.222, 0.261, 0.246, 0.286, -0.002, 0.050),
    "SKU_L": BoxWindow("SKU_L", 0.542, 0.586, 0.599, 0.643, 0.030, 0.083),
}

# 专用开路诊断区（引脚断线/接触断开/SKU双阻漏装）
OPEN_DIAG_WINDOW = BoxWindow("FAULT_OPEN", 0.000, 0.025, 0.880, 1.000, 0.855, 1.000)

# 仅供排查提示的理论故障包络（非合格窗口；匹配结果一律标注为疑似）
SKU_FAULT_SIGNATURES: List[Tuple[BoxWindow, str]] = [
    (BoxWindow("SWAP_S", 0.712, 0.753, 0.737, 0.777, -0.002, 0.050), "疑似 S 型 R4/R5 阻值互换（上 3.30k / 下 10k）"),
    (BoxWindow("SWAP_L", 0.355, 0.398, 0.411, 0.454, 0.030, 0.083), "疑似 L 型 R4/R5 阻值互换（上 15.0k / 下 10k）"),
    (BoxWindow("DNP_R4_S", 0.000, 0.015, 0.016, 0.048, 0.006, 0.048), "疑似漏装 R4（仅剩约 3.30kΩ 到 GND）"),
    (BoxWindow("DNP_R4_L", 0.000, 0.015, 0.111, 0.148, 0.101, 0.148), "疑似漏装 R4（仅剩约 15.0kΩ 到 GND）"),
    (BoxWindow("DNP_R5", 0.884, 0.926, 0.975, 1.000, 0.063, 0.116), "疑似漏装 R5（仅剩约 10kΩ 到 3V3）"),
    (BoxWindow("SHORT_GND", 0.000, 0.015, 0.000, 0.015, -0.015, 0.015), "疑似 SKU/C_SKU 对 GND 短路，或 J1 错位插接"),
    (BoxWindow("SHORT_VCC", 0.985, 1.000, 0.985, 1.000, -0.016, 0.016), "疑似 SKU 对 3V3 短路"),
]


def _nominal_ratio(r_top: Optional[float], r_bot: Optional[float], mode: str) -> float:
    """理论标称值（R_in=∞, R_pull=100.0kΩ，标称电阻）。"""
    gt = 0.0 if r_top is None else 1.0 / r_top
    gb = 0.0 if r_bot is None else 1.0 / r_bot
    gs = gt + gb
    roc = gt / gs
    gpu = 1.0 / R_PULL_NOM if mode == "PU" else 0.0
    gpd = 1.0 / R_PULL_NOM if mode == "PD" else 0.0
    return (gs * roc + gpu) / (gs + gpu + gpd)


def _build_nominal_table() -> Dict[str, Dict[str, float]]:
    defs = {
        "ID_0": (None, R_ID_NOM),
        "ID_1": (R_ID_NOM, None),
        "SKU_S": (R4_TOP_NOM, R5_S_NOM),
        "SKU_L": (R4_TOP_NOM, R5_L_NOM),
    }
    out: Dict[str, Dict[str, float]] = {}
    for key, (rt, rb) in defs.items():
        pd_n = _nominal_ratio(rt, rb, "PD")
        pu_n = _nominal_ratio(rt, rb, "PU")
        out[key] = {"PD": pd_n, "PU": pu_n, "DELTA": pu_n - pd_n}
    return out


NOMINALS = _build_nominal_table()

# =============================================================================
# 2. 数据解析与输入边界校验
# =============================================================================


@dataclass
class PinReading:
    pd: float
    pu: float
    dr: float
    dr_source: str  # "provided" | "computed"


def _normalize_variant(raw: Any) -> Tuple[Optional[str], Optional[str]]:
    """返回 (normalized_variant, error_msg)。未提供时返回 (None, None)。"""
    if raw is None:
        return None, None
    if isinstance(raw, bool):
        return None, "expected 不能为布尔值"
    s = str(raw).strip().upper().replace("_", "-")
    if s == "":
        return None, None
    if s not in VALID_VARIANTS:
        return None, f"expected 非法: {raw!r}（仅允许 A-S / A-L / B-S / B-L）"
    return s, None


def _parse_float(raw: Any, field: str, lo: float, hi: float) -> Tuple[Optional[float], Optional[str]]:
    """严格数值解析：拒绝 bool、空值、下划线数字、NaN、Inf 与越界值。"""
    if raw is None:
        return None, f"{field} 缺失"
    if isinstance(raw, bool):
        return None, f"{field} 不能为布尔值"
    if isinstance(raw, (int, float)):
        val = float(raw)
    else:
        s = str(raw).strip()
        if s == "":
            return None, f"{field} 为空"
        if "_" in s:
            return None, f"{field} 含非法分隔符: {raw!r}"
        try:
            val = float(s)
        except ValueError:
            return None, f"{field} 非有效数字: {raw!r}"
    if not math.isfinite(val):
        return None, f"{field} 含 NaN/Inf 异常值: {raw!r}"
    if val < lo - FLOAT_EPS or val > hi + FLOAT_EPS:
        return None, f"{field}={val} 超出允许范围 [{lo:g}, {hi:g}]"
    if val == 0.0:
        val = 0.0
    return val, None


def _parse_optional_bool(raw: Any, field: str) -> Tuple[bool, Optional[str]]:
    if raw is None:
        return False, None
    if isinstance(raw, bool):
        return raw, None
    s = str(raw).strip().lower()
    if s == "":
        return False, None
    if s in ("1", "true", "yes", "y"):
        return True, None
    if s in ("0", "false", "no", "n"):
        return False, None
    return False, f"{field} 布尔值非法: {raw!r}"


def _variant_pin_states(variant: str) -> Dict[str, str]:
    board, sku = variant.split("-")
    bits = BOARD_CODES[board]
    return {
        "ID2": f"ID_{bits[0]}",
        "ID1": f"ID_{bits[1]}",
        "ID0": f"ID_{bits[2]}",
        "SKU": f"SKU_{sku}",
    }


def _classify_pin(pin: str, reading: PinReading) -> Tuple[Optional[str], bool]:
    """返回 (state_key_or_None, is_open_diag)。严禁最近邻吸附。"""
    is_open = OPEN_DIAG_WINDOW.contains(reading.pd, reading.pu, reading.dr)
    candidates = ("ID_0", "ID_1") if pin in ID_PINS else ("SKU_S", "SKU_L")
    for key in candidates:
        if PASS_WINDOWS[key].contains(reading.pd, reading.pu, reading.dr):
            return key, False
    return None, is_open


def _diagnose_unknown_pin(pin: str, reading: PinReading, is_open: bool) -> List[str]:
    """对窗口外未知引脚给出谨慎的疑似排查提示（明确非定论）。"""
    if is_open:
        if pin == "SKU":
            return ["疑似引脚开路/断线/接触不良，或 R4 与 R5 同时漏装（直流稳态无法区分）"]
        return ["疑似引脚开路/断线/ID 电阻漏装或探针未接触"]

    hints: List[str] = []
    if reading.dr < -0.02:
        hints.append("PU 显著低于 PD（Δr < -0.02），疑似工装上下拉极性接反、电容未稳定或外部异常干扰")

    if pin == "SKU":
        matched = False
        for sig, msg in SKU_FAULT_SIGNATURES:
            if sig.contains(reading.pd, reading.pu, reading.dr):
                hints.append(msg)
                matched = True
        if not matched:
            if 0.44 <= reading.pd <= 0.54 and 0.45 <= reading.pu <= 0.55:
                hints.append("读数居中（~0.50），疑似邻脚连锡/分压串扰或未知异常")
            elif reading.dr > 0.085:
                hints.append("Δr 偏大，疑似源阻过高（如接触电阻过大、阻值放大错料或虚焊）")
            else:
                hints.append("未知 SKU 特征（不在合格窗与已知故障特征包络内）")
    else:
        if PASS_WINDOWS["SKU_S"].contains(reading.pd, reading.pu, reading.dr) or PASS_WINDOWS["SKU_L"].contains(reading.pd, reading.pu, reading.dr):
            hints.append("落入 SKU 分压特征区，疑似 180° 反插或治具线序错位")
        elif 0.45 <= reading.pd <= 0.55 and 0.45 <= reading.pu <= 0.55:
            hints.append("读数接近 0.50，疑似与相邻反向电平 ID 脚连锡")
        elif reading.pd <= 0.025 and 0.026 < reading.pu < 0.880:
            hints.append("疑似下拉阻值偏大/虚焊/接触不良（如混贴 10k/15k 或高阻接触）")
        elif reading.pu >= 0.975 and 0.015 < reading.pd < 0.973:
            hints.append("疑似上拉阻值偏大/虚焊/接触不良（如混贴 10k/15k 或高阻接触）")
        else:
            hints.append("未知 ID 特征（不在 ID_0/ID_1 合格窗内）")
    return hints


def _compute_deviation(readings: Dict[str, PinReading], ref_variant: str) -> Dict[str, Dict[str, Any]]:
    """计算输入比例相对参考版本理论标称的偏差（input - expected_nominal）及窗口边界余量。"""
    state_map = _variant_pin_states(ref_variant)
    dev: Dict[str, Dict[str, Any]] = {}
    for pin in PINS:
        st = state_map[pin]
        nom = NOMINALS[st]
        win = PASS_WINDOWS[st]
        r = readings[pin]
        margs = win.margins(r.pd, r.pu, r.dr)
        dev[pin] = {
            "ref_state": st,
            "PD": {
                "input": round(r.pd, 6),
                "expected_nom": round(nom["PD"], 6),
                "diff": round(r.pd - nom["PD"], 6),
                "in_window": bool(win.pd_lo - FLOAT_EPS <= r.pd <= win.pd_hi + FLOAT_EPS),
                "margin": round(margs["PD"], 6),
            },
            "PU": {
                "input": round(r.pu, 6),
                "expected_nom": round(nom["PU"], 6),
                "diff": round(r.pu - nom["PU"], 6),
                "in_window": bool(win.pu_lo - FLOAT_EPS <= r.pu <= win.pu_hi + FLOAT_EPS),
                "margin": round(margs["PU"], 6),
            },
            "DELTA": {
                "input": round(r.dr, 6),
                "expected_nom": round(nom["DELTA"], 6),
                "diff": round(r.dr - nom["DELTA"], 6),
                "in_window": bool(win.dr_lo - FLOAT_EPS <= r.dr <= win.dr_hi + FLOAT_EPS),
                "margin": round(margs["DELTA"], 6),
            },
        }
    return dev

# =============================================================================
# 3. 单条记录判别核心逻辑
# =============================================================================


def _pin_state_summary(pin_cls: Dict[str, Optional[str]], pin_open: Dict[str, bool]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for p in PINS:
        if pin_open[p]:
            out[p] = "FAULT_OPEN"
        elif pin_cls[p] is not None:
            out[p] = pin_cls[p]  # type: ignore[assignment]
        else:
            out[p] = "OUT_OF_WINDOW"
    return out


def evaluate_record(raw: Any) -> Dict[str, Any]:
    """对单条读数记录执行边界校验、版本识别、偏差计算与谨慎归因。"""
    if not isinstance(raw, dict):
        return {
            "sample_id": "INVALID_RECORD",
            "data_origin": "UNSPECIFIED_NOT_VERIFIED_MEASURED",
            "measurement_claim": "THEORY_WINDOW_CHECK_ONLY_NOT_MEASURED",
            "expected": None,
            "detected_version": None,
            "verdict": "REJECT_INVALID_INPUT",
            "category": "拒判-输入异常",
            "reason": "记录结构非法：须为字典/JSON对象",
            "pin_states": {},
            "aux_issues": [],
            "fault_hints": [],
            "deviation_vs_expected": None,
            "deviation_vs_detected": None,
            "caveat": "输入结构非法，未做版本判别。",
        }

    norm_raw: Dict[str, Any] = {str(k).strip().lower(): v for k, v in raw.items() if k is not None}
    sample_id = str(norm_raw.get("sample_id") or norm_raw.get("id") or "SAMPLE").strip() or "SAMPLE"
    data_origin = str(norm_raw.get("data_origin") or "UNSPECIFIED_NOT_VERIFIED_MEASURED").strip() or "UNSPECIFIED_NOT_VERIFIED_MEASURED"

    errors: List[str] = []
    expected, exp_err = _normalize_variant(norm_raw.get("expected"))
    if exp_err:
        errors.append(exp_err)

    readings: Dict[str, PinReading] = {}
    for pin in PINS:
        lp = pin.lower()
        pd_val, pd_err = _parse_float(norm_raw.get(lp + "_pd"), lp + "_pd", 0.0, 1.0)
        pu_val, pu_err = _parse_float(norm_raw.get(lp + "_pu"), lp + "_pu", 0.0, 1.0)
        if pd_err:
            errors.append(pd_err)
        if pu_err:
            errors.append(pu_err)

        # 支持 *_dr 或 *_delta 两种列名；未提供时自动计算 pu - pd
        dr_raw = norm_raw.get(lp + "_dr")
        if dr_raw is None or (isinstance(dr_raw, str) and dr_raw.strip() == ""):
            dr_raw = norm_raw.get(lp + "_delta")
        dr_provided = dr_raw is not None and not (isinstance(dr_raw, str) and dr_raw.strip() == "")

        if pd_val is not None and pu_val is not None:
            computed_dr = pu_val - pd_val
            if dr_provided:
                dr_val, dr_err = _parse_float(dr_raw, lp + "_dr", -1.0, 1.0)
                if dr_err:
                    errors.append(dr_err)
                elif dr_val is not None:
                    if abs(dr_val - computed_dr) > DELTA_CONSISTENCY_TOL:
                        errors.append(
                            f"{lp}_dr={dr_val:.6f} 与 ({lp}_pu - {lp}_pd)={computed_dr:.6f} 不一致"
                            f"（偏差超过 {DELTA_CONSISTENCY_TOL:g}）"
                        )
                    readings[pin] = PinReading(pd_val, pu_val, dr_val, "provided")
            else:
                readings[pin] = PinReading(pd_val, pu_val, computed_dr, "computed")
        elif dr_provided:
            _, dr_err = _parse_float(dr_raw, lp + "_dr", -1.0, 1.0)
            if dr_err:
                errors.append(dr_err)

    # 可选辅助检查字段：供电电流与测试时序
    icc_raw = norm_raw.get("icc_ma")
    icc_ma: Optional[float] = None
    if icc_raw is not None and not (isinstance(icc_raw, str) and icc_raw.strip() == ""):
        icc_ma, icc_err = _parse_float(icc_raw, "icc_ma", 0.0, 1000.0)
        if icc_err:
            errors.append(icc_err)

    seq_raw = norm_raw.get("sequence")
    sequence: Optional[str] = None
    if seq_raw is not None and not (isinstance(seq_raw, str) and seq_raw.strip() == ""):
        if isinstance(seq_raw, bool):
            errors.append("sequence 不能为布尔值")
        else:
            seq_norm = str(seq_raw).strip().upper().replace("-", "_")
            if seq_norm not in ("PD_FIRST", "PU_FIRST"):
                errors.append(f"sequence 非法: {seq_raw!r}（仅允许 PD_FIRST / PU_FIRST）")
            else:
                sequence = seq_norm

    is_retest, retest_err = _parse_optional_bool(norm_raw.get("is_retest"), "is_retest")
    if retest_err:
        errors.append(retest_err)

    pd_wait_ms: Optional[float] = None
    pd_w_raw = norm_raw.get("pd_wait_ms")
    if pd_w_raw is not None and not (isinstance(pd_w_raw, str) and pd_w_raw.strip() == ""):
        pd_wait_ms, err = _parse_float(pd_w_raw, "pd_wait_ms", 0.0, 1e6)
        if err:
            errors.append(err)

    pu_wait_ms: Optional[float] = None
    pu_w_raw = norm_raw.get("pu_wait_ms")
    if pu_w_raw is not None and not (isinstance(pu_w_raw, str) and pu_w_raw.strip() == ""):
        pu_wait_ms, err = _parse_float(pu_w_raw, "pu_wait_ms", 0.0, 1e6)
        if err:
            errors.append(err)

    if errors:
        return {
            "sample_id": sample_id,
            "data_origin": data_origin,
            "measurement_claim": "THEORY_WINDOW_CHECK_ONLY_NOT_MEASURED",
            "expected": expected,
            "detected_version": None,
            "verdict": "REJECT_INVALID_INPUT",
            "category": "拒判-输入异常",
            "reason": "；".join(errors),
            "pin_states": {},
            "aux_issues": [],
            "fault_hints": [],
            "deviation_vs_expected": None,
            "deviation_vs_detected": None,
            "caveat": "输入未通过边界或一致性校验，未做版本判别；请核查数据源、量程、单位与 NaN/Inf/Δr。",
        }

    # 辅助检查（供电电流窗与 PD->PU 时序）
    aux_issues: List[str] = []
    timing_checked = False
    current_checked = False
    if icc_ma is not None:
        current_checked = True
        if not (ICC_MIN_MA <= icc_ma <= ICC_MAX_MA):
            aux_issues.append(
                f"供电电流 icc_ma={icc_ma:.2f} mA 超出合格窗 [{ICC_MIN_MA:.2f}, {ICC_MAX_MA:.2f}] mA"
                "（可能涉及 LED 漏装/焊反、R_LED 严重错料、错位反插或电源漏电/短路）"
            )
    if sequence is not None:
        timing_checked = True
        if sequence != "PD_FIRST":
            aux_issues.append("测试顺序为 PU_FIRST（非要求 PD_FIRST），存在双阻漏装+100nF 电容保持假通过风险")
    if pd_wait_ms is not None:
        timing_checked = True
        req_pd = PD_WAIT_RETEST_MIN_MS if is_retest else PD_WAIT_FIRST_MIN_MS
        req_label = "复测" if is_retest else "首次上电"
        if pd_wait_ms < req_pd:
            aux_issues.append(f"PD 等待 {pd_wait_ms:g} ms 小于要求下限 {req_pd:g} ms（{req_label}）")
    if pu_wait_ms is not None:
        timing_checked = True
        if pu_wait_ms < PU_WAIT_MIN_MS:
            aux_issues.append(f"PU 等待 {pu_wait_ms:g} ms 小于要求下限 {PU_WAIT_MIN_MS:g} ms")

    # 单引脚窗口分类
    pin_cls: Dict[str, Optional[str]] = {}
    pin_open: Dict[str, bool] = {}
    for pin in PINS:
        st, is_op = _classify_pin(pin, readings[pin])
        pin_cls[pin] = st
        pin_open[pin] = is_op

    dev_vs_exp = _compute_deviation(readings, expected) if expected else None
    caveat_base = (
        "仅按理论推导窗口判定，不代表实物已实测；直流电压比不覆盖 0Ω ID 阻、"
        "电容漏装/错容、冗余电源单脚虚焊、同电位邻脚连锡（A:J1.2-J1.3 / B:J1.4-J1.5）"
        "及 3.30kΩ 混贴 ID 脚边角风险。"
    )
    if not current_checked:
        caveat_base += " 未提供 icc_ma（未核查 LED/供电电流）。"
    if not timing_checked:
        caveat_base += " 未提供时序字段（请确认采集顺序符合 PD>=15ms[复测>=40ms] -> PU>=50ms）。"

    pin_states = _pin_state_summary(pin_cls, pin_open)

    # 1) 优先识别 180° 反插（J1.3 ID2 <-> J1.6 SKU，J1.4 ID1 <-> J1.5 ID0）
    id2_as_sku = next(
        (k for k in ("SKU_S", "SKU_L") if PASS_WINDOWS[k].contains(readings["ID2"].pd, readings["ID2"].pu, readings["ID2"].dr)),
        None,
    )
    sku_as_id = next(
        (k for k in ("ID_0", "ID_1") if PASS_WINDOWS[k].contains(readings["SKU"].pd, readings["SKU"].pu, readings["SKU"].dr)),
        None,
    )
    if id2_as_sku is not None and sku_as_id is not None:
        id1_as_id = next(
            (k for k in ("ID_0", "ID_1") if PASS_WINDOWS[k].contains(readings["ID1"].pd, readings["ID1"].pu, readings["ID1"].dr)),
            None,
        )
        id0_as_id = next(
            (k for k in ("ID_0", "ID_1") if PASS_WINDOWS[k].contains(readings["ID0"].pd, readings["ID0"].pu, readings["ID0"].dr)),
            None,
        )
        rev_hint = "JIG_ID2 落入 SKU 窗且 JIG_SKU 落入 ID 窗，高度疑似 J1 180° 反插"
        rev_cand: Optional[str] = None
        if id1_as_id is not None and id0_as_id is not None:
            unrev_bits = (sku_as_id[-1], id0_as_id[-1], id1_as_id[-1])
            unrev_board = CODE_TO_BOARD.get(unrev_bits)
            if unrev_board:
                rev_cand = f"{unrev_board}-{id2_as_sku[-1]}"
                if expected and rev_cand != expected:
                    rev_hint += f"；反向还原疑似为 {rev_cand}，与期望 {expected} 不符（反插外可能同时混板或错装）"
                elif expected:
                    rev_hint += f"；反向还原与期望 {expected} 一致，建议正插后重判（本次拒判）"
                else:
                    rev_hint += f"；反向还原疑似为 {rev_cand}（仅作排查参考，本次拒判）"
        return {
            "sample_id": sample_id,
            "data_origin": data_origin,
            "measurement_claim": "THEORY_WINDOW_CHECK_ONLY_NOT_MEASURED",
            "expected": expected,
            "detected_version": None,
            "verdict": "REJECT_REV180",
            "category": "拒判-疑似180°反插",
            "reason": rev_hint,
            "pin_states": pin_states,
            "aux_issues": aux_issues,
            "fault_hints": [rev_hint] + ([f"反向还原候选={rev_cand}"] if rev_cand else []),
            "deviation_vs_expected": dev_vs_exp,
            "deviation_vs_detected": None,
            "caveat": caveat_base,
        }

    # 2) 开路诊断（任一脚命中 FAULT_OPEN）
    open_pins = [p for p in PINS if pin_open[p]]
    if open_pins:
        hints = [f"{p}: {_diagnose_unknown_pin(p, readings[p], True)[0]}" for p in open_pins]
        if expected:
            exp_b, exp_s = expected.split("-")
            if all(pin_cls[p] is not None for p in ID_PINS):
                b_bits = (pin_cls["ID2"][-1], pin_cls["ID1"][-1], pin_cls["ID0"][-1])  # type: ignore[index]
                b_seen = CODE_TO_BOARD.get(b_bits)
                if b_seen and b_seen != exp_b:
                    hints.append(f"其余 ID 脚读作 {b_seen} 板，与期望 {exp_b} 板不符（开路外可能同时错板）")
            sku_state = pin_cls["SKU"]
            if sku_state is not None and sku_state[-1] != exp_s:
                hints.append(f"SKU 脚读作 {sku_state[-1]} 型，与期望 {exp_s} 型不符（开路外可能同时错装或混板）")
        joined_open = ",".join(open_pins)
        return {
            "sample_id": sample_id,
            "data_origin": data_origin,
            "measurement_claim": "THEORY_WINDOW_CHECK_ONLY_NOT_MEASURED",
            "expected": expected,
            "detected_version": None,
            "verdict": "REJECT_OPEN",
            "category": "拒判-开路/断线/全漏装",
            "reason": f"引脚 {joined_open} 落入 FAULT_OPEN 诊断区，不予判别版本",
            "pin_states": pin_states,
            "aux_issues": aux_issues,
            "fault_hints": hints,
            "deviation_vs_expected": dev_vs_exp,
            "deviation_vs_detected": None,
            "caveat": caveat_base,
        }

    # 3) 窗口外未知读数（扣除未知情况，不做最近邻吸附）
    bad_pins = [p for p in PINS if pin_cls[p] is None]
    if bad_pins:
        hints = []
        for p in bad_pins:
            for h in _diagnose_unknown_pin(p, readings[p], False):
                hints.append(f"{p}: {h}")
        if expected:
            exp_b, exp_s = expected.split("-")
            if all(pin_cls[p] is not None for p in ID_PINS):
                bits = (pin_cls["ID2"][-1], pin_cls["ID1"][-1], pin_cls["ID0"][-1])  # type: ignore[index]
                b_seen = CODE_TO_BOARD.get(bits)
                if b_seen is None:
                    bit_str = "".join(bits)
                    hints.append(f"ID 码 {bit_str} 非法（不在 101/011 内），无法确认为 A 或 B 板")
                elif b_seen != exp_b:
                    hints.append(f"ID 码读作 {b_seen} 板，与期望 {exp_b} 板不符（可能同时存在错板与越界故障）")
            sku_state = pin_cls["SKU"]
            if sku_state is not None and sku_state[-1] != exp_s:
                hints.append(f"SKU 读作 {sku_state[-1]} 型，与期望 {exp_s} 型不符（可能同时存在错装/混板与 ID 越界）")
        joined_bad = ",".join(bad_pins)
        return {
            "sample_id": sample_id,
            "data_origin": data_origin,
            "measurement_claim": "THEORY_WINDOW_CHECK_ONLY_NOT_MEASURED",
            "expected": expected,
            "detected_version": None,
            "verdict": "REJECT_OUT_OF_WINDOW",
            "category": "拒判-窗口外未知情况",
            "reason": f"引脚 {joined_bad} 超出全部合法 PD/PU/Δr 窗口，已扣除不予识别版本",
            "pin_states": pin_states,
            "aux_issues": aux_issues,
            "fault_hints": hints,
            "deviation_vs_expected": dev_vs_exp,
            "deviation_vs_detected": None,
            "caveat": caveat_base,
        }

    # 4) 四脚均在单脚合法窗口 -> 校验 ID 编码合法性
    id_bits = (pin_cls["ID2"][-1], pin_cls["ID1"][-1], pin_cls["ID0"][-1])  # type: ignore[index]
    bit_str = "".join(id_bits)
    sku_code = pin_cls["SKU"][-1]  # type: ignore[index]
    board_code = CODE_TO_BOARD.get(id_bits)
    if board_code is None:
        hints = [f"ID 码为 {bit_str}，不属于合法编码 A(101) 或 B(011)，不予猜版"]
        if expected:
            exp_b, exp_s = expected.split("-")
            exp_bits = BOARD_CODES[exp_b]
            diff_bits = ",".join(f"{p}:{eb}->{sb}" for p, eb, sb in zip(ID_PINS, exp_bits, id_bits) if eb != sb)
            hints.append(f"相对期望 {exp_b} 板变化的 ID 位: {diff_bits}（疑似邻脚连锡、错铜线或错接）")
            if sku_code != exp_s:
                hints.append(f"同时 SKU 读作 {sku_code} 型，与期望 {exp_s} 型不符（可能叠加错装或混板）")
        return {
            "sample_id": sample_id,
            "data_origin": data_origin,
            "measurement_claim": "THEORY_WINDOW_CHECK_ONLY_NOT_MEASURED",
            "expected": expected,
            "detected_version": None,
            "verdict": "REJECT_INVALID_ID_CODE",
            "category": "拒判-非法ID编码",
            "reason": f"四脚均在单脚窗内，但 ID2..ID0={bit_str} 非合法编码（仅允许 101/011）",
            "pin_states": pin_states,
            "aux_issues": aux_issues,
            "fault_hints": hints,
            "deviation_vs_expected": dev_vs_exp,
            "deviation_vs_detected": None,
            "caveat": caveat_base,
        }

    # 5) 确切识别出合法版本
    detected = f"{board_code}-{sku_code}"
    dev_vs_det = _compute_deviation(readings, detected)

    if expected is None:
        if aux_issues:
            aux_text = "；".join(aux_issues)
            return {
                "sample_id": sample_id,
                "data_origin": data_origin,
                "measurement_claim": "THEORY_WINDOW_CHECK_ONLY_NOT_MEASURED",
                "expected": None,
                "detected_version": detected,
                "verdict": "HOLD_AUX_CHECK_FAIL",
                "category": "暂扣-电测匹配但辅助项异常",
                "reason": f"信号比值匹配 {detected}，但存在电流/时序异常：{aux_text}",
                "pin_states": pin_states,
                "aux_issues": aux_issues,
                "fault_hints": aux_issues[:],
                "deviation_vs_expected": None,
                "deviation_vs_detected": dev_vs_det,
                "caveat": caveat_base,
            }
        return {
            "sample_id": sample_id,
            "data_origin": data_origin,
            "measurement_claim": "THEORY_WINDOW_CHECK_ONLY_NOT_MEASURED",
            "expected": None,
            "detected_version": detected,
            "verdict": "IDENTIFIED",
            "category": "已识别-未比对期望型号",
            "reason": f"四脚均落入合法窗口，识别版本为 {detected}（未提供 expected，未执行错板/错装比对）",
            "pin_states": pin_states,
            "aux_issues": [],
            "fault_hints": [],
            "deviation_vs_expected": None,
            "deviation_vs_detected": dev_vs_det,
            "caveat": caveat_base,
        }

    exp_board, exp_sku = expected.split("-")
    if detected == expected:
        if aux_issues:
            aux_text = "；".join(aux_issues)
            return {
                "sample_id": sample_id,
                "data_origin": data_origin,
                "measurement_claim": "THEORY_WINDOW_CHECK_ONLY_NOT_MEASURED",
                "expected": expected,
                "detected_version": detected,
                "verdict": "HOLD_AUX_CHECK_FAIL",
                "category": "暂扣-型号一致但辅助项异常",
                "reason": f"信号比值匹配期望 {expected}，但辅助检查未通过：{aux_text}",
                "pin_states": pin_states,
                "aux_issues": aux_issues,
                "fault_hints": aux_issues[:],
                "deviation_vs_expected": dev_vs_exp,
                "deviation_vs_detected": dev_vs_det,
                "caveat": caveat_base,
            }
        tail = "且电流/时序校验通过" if (current_checked and timing_checked) else ""
        return {
            "sample_id": sample_id,
            "data_origin": data_origin,
            "measurement_claim": "THEORY_WINDOW_CHECK_ONLY_NOT_MEASURED",
            "expected": expected,
            "detected_version": detected,
            "verdict": "PASS",
            "category": "通过-与期望一致",
            "reason": f"四脚 PD/PU/Δr 均落入 {expected} 合法窗口" + tail,
            "pin_states": pin_states,
            "aux_issues": [],
            "fault_hints": [],
            "deviation_vs_expected": dev_vs_exp,
            "deviation_vs_detected": dev_vs_det,
            "caveat": caveat_base,
        }

    # 谨慎区分：错板 / 错装（或同板混料）/ 两者并存（或整板错拿）
    if board_code != exp_board and sku_code == exp_sku:
        verdict = "MISMATCH_BOARD_ONLY"
        category = "不符-疑似错板"
        reason = (
            f"期望 {expected}，识别为 {detected}：仅 ID 编码不符（{exp_board}->{board_code}），SKU 同为 {sku_code}。"
            "主要怀疑错板/混板（仅凭电测不能排除治具 ID2↔ID1 线序交叉或飞线改码）"
        )
    elif board_code == exp_board and sku_code != exp_sku:
        verdict = "MISMATCH_SKU_ONLY"
        category = "不符-疑似错装或同板型SKU混料"
        exp_r5 = "3.30kΩ" if exp_sku == "S" else "15.0kΩ"
        det_r5 = "3.30kΩ" if sku_code == "S" else "15.0kΩ"
        reason = (
            f"期望 {expected}，识别为 {detected}：ID 编码同为 {board_code}，仅 SKU 档位不符（{exp_sku}->{sku_code}）。"
            f"可能是 R5 阻值错装（期望 {exp_r5}，读近 {det_r5}），"
            f"也可能是成品 {detected} 混入 {expected} 批次（仅凭电测无法区分）"
        )
    else:
        verdict = "MISMATCH_BOARD_AND_SKU"
        category = "不符-错板且SKU不符（或两者并存）"
        reason = (
            f"期望 {expected}，识别为 {detected}：ID（{exp_board}->{board_code}）与 SKU（{exp_sku}->{sku_code}）均不符。"
            f"可能是整板错拿为 {detected} 成品，也可能是错板与 R5 错装两者同时发生（仅凭电测无法区分）"
        )

    if aux_issues:
        reason += "；另伴随辅助项异常：" + "；".join(aux_issues)
    return {
        "sample_id": sample_id,
        "data_origin": data_origin,
        "measurement_claim": "THEORY_WINDOW_CHECK_ONLY_NOT_MEASURED",
        "expected": expected,
        "detected_version": detected,
        "verdict": verdict,
        "category": category,
        "reason": reason,
        "pin_states": pin_states,
        "aux_issues": aux_issues,
        "fault_hints": [reason],
        "deviation_vs_expected": dev_vs_exp,
        "deviation_vs_detected": dev_vs_det,
        "caveat": caveat_base,
    }



def main():
    ap = argparse.ArgumentParser(description='TraceKey 比值读数判定。仅供工装验证，不是实物合格证。')
    ap.add_argument('csv_file', type=Path, nargs='?', help='UTF-8 CSV；省略时执行内置合成数据自检')
    ap.add_argument('--json', action='store_true', help='输出完整 JSON')
    ns = ap.parse_args()
    demo = ns.csv_file is None
    path = ns.csv_file or Path(__file__).with_name('模拟样本.csv')
    with path.open('r', encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    if not rows:
        ap.error('没有样本')
    results = [evaluate_record(row) for row in rows]
    if ns.json:
        print(json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        print('合成样本自检（非实测）' if demo else '用户输入（未验证采集来源）；PASS 仅指与预期窗口匹配')
        for r in results:
            print(r['sample_id'],r['verdict'],r['reason'],sep=' | ')
    if demo:
        return 0 if all(res['verdict']==row['demo_verdict'] for row,res in zip(rows,results)) else 1
    return 0 if all(res['verdict']=='PASS' for res in results) else 1

if __name__ == '__main__':
    sys.exit(main())
