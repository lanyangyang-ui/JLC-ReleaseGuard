#!/usr/bin/env python3
"""
最终版硬件识别判定复现与最坏角落校验脚本（理论推导，非实测）

适用定型规格：
  - 供电：3.30 V ±5% 外部限流工装电源；C_PWR = 100 nF ±20%；红 LED 串 1 kΩ
  - 连接器 J1（1x8, 2.54 mm）：1:GND, 2:3V3, 3:ID2, 4:ID1, 5:ID0, 6:SKU, 7:3V3, 8:GND
  - ID2..ID0：各 1.00 kΩ ±1% 铜线接 3V3 或 GND（A=101, B=011）
  - SKU 分压（非对称定型）：R4(上)=10.0 kΩ ±1%，R5(下)=3.30 kΩ ±1%(S型) 或 15.0 kΩ ±1%(L型)
  - SKU 滤波电容：C_SKU = 100 nF ±20% 对地直连 J1.6
  - 工装接口：仅高阻输入（R_in >= 1 MΩ 对地），每路可切换 100 kΩ ±1% 至 GND(PD) 或 VCC(PU)，
              测量比值 r = V_meas / V_CC 综合误差 ±0.01（相对满量程 VCC）

仅依赖 Python 标准库。运行后生成同目录 windows.csv 并执行全项断言自检。
"""

from __future__ import annotations

import csv
import itertools
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

# =============================================================================
# 1. 定型理论参数（非实测数据，不涉及具体器件厂商）
# =============================================================================

VCC_NOM = 3.300
VCC_TOL = 0.05
VCC_MIN = VCC_NOM * (1.0 - VCC_TOL)  # 3.135 V
VCC_MAX = VCC_NOM * (1.0 + VCC_TOL)  # 3.465 V

R_TOL_1PCT = 0.01
R_TOL_5PCT = 0.05
C_TOL_20PCT = 0.20

R_ID_NOM = 1_000.0        # 1.00 kOhm ±1%
R4_TOP_NOM = 10_000.0     # R4 上阻 10.0 kOhm ±1%
R5_S_NOM = 3_300.0        # R5 下阻 S型 3.30 kOhm ±1%
R5_L_NOM = 15_000.0       # R5 下阻 L型 15.0 kOhm ±1%
R_LED_NOM = 1_000.0       # 红 LED 限流电阻 1 kOhm

C_SKU_NOM = 100e-9        # 100 nF ±20%
C_PWR_NOM = 100e-9        # 100 nF ±20%

# 通用红色指示 LED 理论正偏压降范围
LED_VF_MIN = 1.50
LED_VF_NOM = 1.90
LED_VF_MAX = 2.20

# 工装接口理论模型
R_PULL_NOM = 100_000.0    # 100 kOhm ±1%
R_IN_MIN = 1_000_000.0    # >= 1 MOhm 对地
R_IN_CORNERS = (R_IN_MIN, math.inf)
RATIO_ERR = 0.01          # 测量比值综合误差 ±0.01（相对满量程）

# 工程护边（吸收正常接触电阻<=100Ω、地/电源压降<=2Ω与微弱RC残余）
GUARDBAND = 0.005

BOARD_IDS: Dict[str, Tuple[int, int, int]] = {
    "A": (1, 0, 1),
    "B": (0, 1, 1),
}

SKU_R5_MAP: Dict[str, float] = {
    "S": R5_S_NOM,
    "L": R5_L_NOM,
}


def tol_pair(nom: float, tol: float) -> Tuple[float, float]:
    if math.isinf(nom) or nom == 0.0:
        return (nom, nom)
    return (nom * (1.0 - tol), nom * (1.0 + tol))


def clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def parallel(r1: float, r2: float) -> float:
    if r1 == 0.0 or r2 == 0.0:
        return 0.0
    if math.isinf(r1):
        return r2
    if math.isinf(r2):
        return r1
    return 1.0 / (1.0 / r1 + 1.0 / r2)


# =============================================================================
# 2. 解析戴维南节点模型与最坏角落遍历
# =============================================================================


@dataclass(frozen=True)
class Interval:
    true_min: float
    true_max: float
    meas_min: float
    meas_max: float


@dataclass(frozen=True)
class PinWindow:
    state_id: str
    pd_lo: float
    pd_hi: float
    pu_lo: float
    pu_hi: float
    dr_lo: float
    dr_hi: float


def eval_node_ratio(
    r_top: float,
    r_bot: float,
    pull_mode: str,
    r_pull: float,
    r_in: float,
    r_c: float = 0.0,
    v_brd_vcc: float = 1.0,
    v_brd_gnd: float = 0.0,
) -> float:
    """解析计算单脚归一化真实比值 r = V_meas / V_CC。"""
    g_in = 0.0 if math.isinf(r_in) else 1.0 / r_in
    g_pu = (1.0 / r_pull) if pull_mode == "PU" else 0.0
    g_pd = (1.0 / r_pull) if pull_mode == "PD" else 0.0

    if math.isinf(r_top) and math.isinf(r_bot):
        r_th = math.inf
        r_oc = 0.0
    elif r_top == 0.0 and r_bot == 0.0:
        raise ValueError("r_top 与 r_bot 不可同时为 0")
    elif r_top == 0.0:
        r_th = 0.0
        r_oc = v_brd_vcc
    elif r_bot == 0.0:
        r_th = 0.0
        r_oc = v_brd_gnd
    else:
        g_top = 0.0 if math.isinf(r_top) else 1.0 / r_top
        g_bot = 0.0 if math.isinf(r_bot) else 1.0 / r_bot
        r_th = 1.0 / (g_top + g_bot)
        r_oc = (g_top * v_brd_vcc + g_bot * v_brd_gnd) * r_th

    r_src = r_th + r_c
    if r_src == 0.0:
        return r_oc
    if math.isinf(r_src):
        g_tot = g_pu + g_pd + g_in
        return math.nan if g_tot == 0.0 else g_pu / g_tot
    g_src = 1.0 / r_src
    return (g_src * r_oc + g_pu) / (g_src + g_pu + g_pd + g_in)


def sweep_pin(
    r_top_pair: Tuple[float, float],
    r_bot_pair: Tuple[float, float],
    r_c: float = 0.0,
    v_brd_vcc: float = 1.0,
    v_brd_gnd: float = 0.0,
) -> Dict[str, Interval]:
    """遍历全部电阻与输入阻抗角落，输出 PD、PU、DELTA 及 HZ 理论包络。"""
    r_pull_pair = tol_pair(R_PULL_NOM, R_TOL_1PCT)
    pd_v: List[float] = []
    pu_v: List[float] = []
    hz_v: List[float] = []
    dr_v: List[float] = []
    dr_meas_v: List[float] = []

    for rt, rb, r_in in itertools.product(r_top_pair, r_bot_pair, R_IN_CORNERS):
        vhz = eval_node_ratio(rt, rb, "HZ", R_PULL_NOM, r_in, r_c, v_brd_vcc, v_brd_gnd)
        if not math.isnan(vhz):
            hz_v.append(vhz)
        for r_pd in r_pull_pair:
            vpd = eval_node_ratio(rt, rb, "PD", r_pd, r_in, r_c, v_brd_vcc, v_brd_gnd)
            pd_v.append(vpd)
            for r_pu in r_pull_pair:
                vpu = eval_node_ratio(rt, rb, "PU", r_pu, r_in, r_c, v_brd_vcc, v_brd_gnd)
                pu_v.append(vpu)
                dr_v.append(vpu - vpd)
                for epd, epu in itertools.product((-RATIO_ERR, RATIO_ERR), (-RATIO_ERR, RATIO_ERR)):
                    dr_meas_v.append(clamp01(vpu + epu) - clamp01(vpd + epd))

    out: Dict[str, Interval] = {
        "PD": Interval(min(pd_v), max(pd_v), clamp01(min(pd_v) - RATIO_ERR), clamp01(max(pd_v) + RATIO_ERR)),
        "PU": Interval(min(pu_v), max(pu_v), clamp01(min(pu_v) - RATIO_ERR), clamp01(max(pu_v) + RATIO_ERR)),
        "DELTA": Interval(min(dr_v), max(dr_v), min(dr_meas_v), max(dr_meas_v)),
    }
    if hz_v:
        out["HZ"] = Interval(min(hz_v), max(hz_v), clamp01(min(hz_v) - RATIO_ERR), clamp01(max(hz_v) + RATIO_ERR))
    return out


def make_window(state_id: str, res: Dict[str, Interval]) -> PinWindow:
    def expand(iv: Interval, clamp_unit: bool) -> Tuple[float, float]:
        lo = math.floor((iv.meas_min - GUARDBAND) * 1000.0) / 1000.0
        hi = math.ceil((iv.meas_max + GUARDBAND) * 1000.0) / 1000.0
        if clamp_unit:
            lo, hi = max(0.0, lo), min(1.0, hi)
        return (lo, hi)

    pd_lo, pd_hi = expand(res["PD"], True)
    pu_lo, pu_hi = expand(res["PU"], True)
    dr_lo, dr_hi = expand(res["DELTA"], False)
    return PinWindow(state_id, pd_lo, pd_hi, pu_lo, pu_hi, dr_lo, dr_hi)


def overlap_1d(a_lo: float, a_hi: float, b_lo: float, b_hi: float) -> bool:
    return not (a_hi < b_lo or b_hi < a_lo)


def gap_1d(a_lo: float, a_hi: float, b_lo: float, b_hi: float) -> float:
    """两区间净间隙；<=0 表示重叠。"""
    if a_hi < b_lo:
        return b_lo - a_hi
    if b_hi < a_lo:
        return a_lo - b_hi
    return -min(a_hi - b_lo, b_hi - a_lo)


def overlaps_window(res: Dict[str, Interval], win: PinWindow) -> bool:
    return (
        overlap_1d(res["PD"].meas_min, res["PD"].meas_max, win.pd_lo, win.pd_hi)
        and overlap_1d(res["PU"].meas_min, res["PU"].meas_max, win.pu_lo, win.pu_hi)
        and overlap_1d(res["DELTA"].meas_min, res["DELTA"].meas_max, win.dr_lo, win.dr_hi)
    )


def inside_window(res: Dict[str, Interval], win: PinWindow) -> bool:
    return (
        res["PD"].meas_min >= win.pd_lo and res["PD"].meas_max <= win.pd_hi
        and res["PU"].meas_min >= win.pu_lo and res["PU"].meas_max <= win.pu_hi
        and res["DELTA"].meas_min >= win.dr_lo and res["DELTA"].meas_max <= win.dr_hi
    )


def bisect_upper(pred: Callable[[float], bool], lo: float, hi: float, iters: int = 60) -> float:
    assert pred(lo) and not pred(hi)
    for _ in range(iters):
        mid = 0.5 * (lo + hi)
        if pred(mid):
            lo = mid
        else:
            hi = mid
    return lo


def bisect_lower(pred: Callable[[float], bool], lo: float, hi: float, iters: int = 60) -> float:
    assert not pred(lo) and pred(hi)
    for _ in range(iters):
        mid = 0.5 * (lo + hi)
        if pred(mid):
            hi = mid
        else:
            lo = mid
    return hi


# =============================================================================
# 3. 全板 KCL 求解器（校验断地、断3V3 等全板耦合故障）
# =============================================================================


def solve_linear(a_mat: List[List[float]], b_vec: List[float]) -> List[float]:
    n = len(b_vec)
    aug = [row[:] + [b_vec[i]] for i, row in enumerate(a_mat)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[piv][col]) < 1e-18:
            raise ValueError("奇异矩阵")
        if piv != col:
            aug[col], aug[piv] = aug[piv], aug[col]
        pv = aug[col][col]
        for j in range(col, n + 1):
            aug[col][j] /= pv
        for r in range(n):
            if r != col and aug[r][col] != 0.0:
                f = aug[r][col]
                for j in range(col, n + 1):
                    aug[r][j] -= f * aug[col][j]
    return [aug[i][n] for i in range(n)]


def solve_board(
    board_type: str,
    sku_type: str,
    pull_modes: Dict[str, str],
    vcc_ok: bool,
    gnd_ok: bool,
    r_scale: float,
    r_pull: float,
    r_in: float,
    vcc_v: float,
    led_vf: float,
) -> Dict[str, float]:
    nodes = ["BRD_3V3", "BRD_GND", "ID2", "ID1", "ID0", "SKU"]
    idx = {k: i for i, k in enumerate(nodes)}

    def run(led_on: bool) -> Dict[str, float]:
        n = len(nodes)
        g = [[0.0] * n for _ in range(n)]
        iv = [0.0] * n

        def add_r(u: str, v: str, r: float) -> None:
            if math.isinf(r):
                return
            cond = 1.0 / r
            if u in idx and v in idx:
                iu, ivx = idx[u], idx[v]
                g[iu][iu] += cond
                g[ivx][ivx] += cond
                g[iu][ivx] -= cond
                g[ivx][iu] -= cond
            elif u in idx:
                iu = idx[u]
                g[iu][iu] += cond
                if v == "JIG_VCC":
                    iv[iu] += cond
            elif v in idx:
                ivx = idx[v]
                g[ivx][ivx] += cond
                if u == "JIG_VCC":
                    iv[ivx] += cond

        if vcc_ok:
            add_r("BRD_3V3", "JIG_VCC", 1e-6)
        if gnd_ok:
            add_r("BRD_GND", "JIG_GND", 1e-6)
        for pin, bit in zip(("ID2", "ID1", "ID0"), BOARD_IDS[board_type]):
            add_r(pin, "BRD_3V3" if bit else "BRD_GND", R_ID_NOM * r_scale)
        add_r("SKU", "BRD_3V3", R4_TOP_NOM * r_scale)
        add_r("SKU", "BRD_GND", SKU_R5_MAP[sku_type] * r_scale)
        if led_on:
            cond = 1.0 / R_LED_NOM
            iu, ivx = idx["BRD_3V3"], idx["BRD_GND"]
            g[iu][iu] += cond
            g[ivx][ivx] += cond
            g[iu][ivx] -= cond
            g[ivx][iu] -= cond
            vf_r = led_vf / vcc_v
            iv[iu] += cond * vf_r
            iv[ivx] -= cond * vf_r
        for pin in ("ID2", "ID1", "ID0", "SKU"):
            add_r(pin, "JIG_GND", r_in)
            if pull_modes[pin] == "PD":
                add_r(pin, "JIG_GND", r_pull)
            elif pull_modes[pin] == "PU":
                add_r(pin, "JIG_VCC", r_pull)
        sol = solve_linear(g, iv)
        return {k: sol[idx[k]] for k in nodes}

    s_off = run(False)
    if s_off["BRD_3V3"] - s_off["BRD_GND"] <= led_vf / vcc_v:
        return s_off
    return run(True)


# =============================================================================
# 4. 电流预算与 PD -> PU 时序校核
# =============================================================================


def eval_power_and_timing() -> Dict[str, float]:
    i_led_min = (VCC_MIN - LED_VF_MAX) / (R_LED_NOM * 1.05)
    i_led_nom = (VCC_NOM - LED_VF_NOM) / R_LED_NOM
    i_led_max = (VCC_MAX - LED_VF_MIN) / (R_LED_NOM * 0.95)

    i_sku_s_max = VCC_MAX / ((R4_TOP_NOM + R5_S_NOM) * 0.99)
    i_sku_s_nom = VCC_NOM / (R4_TOP_NOM + R5_S_NOM)
    i_sku_l_min = VCC_MIN / ((R4_TOP_NOM + R5_L_NOM) * 1.01)
    i_sku_l_nom = VCC_NOM / (R4_TOP_NOM + R5_L_NOM)
    i_sku_l_max = VCC_MAX / ((R4_TOP_NOM + R5_L_NOM) * 0.99)

    r_pd_eff_min = parallel(R_PULL_NOM * 0.99, R_IN_MIN)
    i_jig_pd_max = 2.0 * VCC_MAX / (R_ID_NOM * 0.99 + r_pd_eff_min) + VCC_MAX * 0.60 / r_pd_eff_min

    i_tot_min = i_led_min + i_sku_l_min
    i_tot_nom_l = i_led_nom + i_sku_l_nom
    i_tot_nom_s = i_led_nom + i_sku_s_nom
    i_tot_max = i_led_max + i_sku_s_max + i_jig_pd_max

    c_sku_max = C_SKU_NOM * (1.0 + C_TOL_20PCT)  # 120 nF
    r_th_s_max = parallel(R4_TOP_NOM * 1.01, R5_S_NOM * 1.01)
    r_th_l_max = parallel(R4_TOP_NOM * 1.01, R5_L_NOM * 1.01)
    r_th_s_pull_max = parallel(r_th_s_max, R_PULL_NOM * 1.01)
    r_th_l_pull_max = parallel(r_th_l_max, R_PULL_NOM * 1.01)

    tau_s_hz = r_th_s_max * c_sku_max
    tau_l_hz = r_th_l_max * c_sku_max
    tau_s_pull = r_th_s_pull_max * c_sku_max
    tau_l_pull = r_th_l_pull_max * c_sku_max
    tau_open_pd_max = (R_PULL_NOM * 1.01) * c_sku_max  # R_in=inf 最慢放电
    tau_open_pu_max = parallel(R_PULL_NOM * 1.01, R_IN_MIN) * c_sku_max
    r_open_pu_inf_min = R_IN_MIN / (R_PULL_NOM * 1.01 + R_IN_MIN)

    # 正常板最慢(L型)收敛时间（残余误差 <= 0.001 与 <= 0.0005）
    t_l_pwrup_1e3 = tau_l_hz * math.log(0.61 / 0.001)
    t_l_pwrup_5e4 = tau_l_hz * math.log(0.61 / 0.0005)
    t_l_sw_1e3 = tau_l_pull * math.log(0.060 / 0.001)

    # 推荐 PD -> PU 时序下的关键残余/终值验证
    # 1) 初态 0V 上电 PD 等待 15 ms：正常板残余误差
    err_l_pd_15ms = 0.61 * math.exp(-0.015 / tau_l_pull)
    # 2) 连续复测带满残压(1.0)时 PD 等待 40 ms：双阻漏装+100nF 残压
    r_open_pd_40ms = math.exp(-0.040 / tau_open_pd_max)
    # 3) 切 PU 后等待 50 ms：双阻漏装+100nF 充电值（从0起充）
    r_open_pu_50ms = r_open_pu_inf_min * (1.0 - math.exp(-0.050 / tau_open_pu_max))

    # 反向反例：若误用 PU -> PD 且等待偏短（PU=9.8ms, PD=1.0ms），双阻漏装+100nF(标称10ms)假通过 L 型！
    tau_open_nom = R_PULL_NOM * C_SKU_NOM
    trap_pu = 1.0 - math.exp(-0.0098 / tau_open_nom)
    trap_pd = trap_pu * math.exp(-0.0010 / tau_open_nom)
    trap_dr = trap_pu - trap_pd

    return {
        "i_tot_min_mA": i_tot_min * 1e3,
        "i_tot_nom_l_mA": i_tot_nom_l * 1e3,
        "i_tot_nom_s_mA": i_tot_nom_s * 1e3,
        "i_tot_max_mA": i_tot_max * 1e3,
        "i_sku_s_max_mA": i_sku_s_max * 1e3,
        "i_sku_l_max_mA": i_sku_l_max * 1e3,
        "tau_s_hz_ms": tau_s_hz * 1e3,
        "tau_l_hz_ms": tau_l_hz * 1e3,
        "tau_s_pull_ms": tau_s_pull * 1e3,
        "tau_l_pull_ms": tau_l_pull * 1e3,
        "tau_open_pd_max_ms": tau_open_pd_max * 1e3,
        "t_l_pwrup_1e3_ms": t_l_pwrup_1e3 * 1e3,
        "t_l_pwrup_5e4_ms": t_l_pwrup_5e4 * 1e3,
        "t_l_sw_1e3_ms": t_l_sw_1e3 * 1e3,
        "err_l_pd_15ms": err_l_pd_15ms,
        "r_open_pd_40ms": r_open_pd_40ms,
        "r_open_pu_50ms": r_open_pu_50ms,
        "trap_pu": trap_pu,
        "trap_pd": trap_pd,
        "trap_dr": trap_dr,
    }


# =============================================================================
# 5. 主流程：计算窗口、运行全项断言、输出 windows.csv
# =============================================================================


def main() -> int:
    rows: List[Dict[str, str]] = []

    def emit(
        group: str,
        state_id: str,
        pin: str,
        res: Dict[str, Interval],
        win: Optional[PinWindow],
        verdict: str,
        notes: str,
        include_hz: bool = False,
    ) -> None:
        modes = ("PD", "PU", "DELTA", "HZ") if (include_hz and "HZ" in res) else ("PD", "PU", "DELTA")
        for m in modes:
            iv = res[m]
            if win is None or m == "HZ":
                w_lo, w_hi = "", ""
            elif m == "PD":
                w_lo, w_hi = f"{win.pd_lo:.3f}", f"{win.pd_hi:.3f}"
            elif m == "PU":
                w_lo, w_hi = f"{win.pu_lo:.3f}", f"{win.pu_hi:.3f}"
            else:
                w_lo, w_hi = f"{win.dr_lo:.3f}", f"{win.dr_hi:.3f}"
            rows.append({
                "group": group,
                "state_id": state_id,
                "pin": pin,
                "mode": m,
                "r_true_min": f"{iv.true_min:.6f}",
                "r_true_max": f"{iv.true_max:.6f}",
                "r_meas_min": f"{iv.meas_min:.6f}",
                "r_meas_max": f"{iv.meas_max:.6f}",
                "win_lo": w_lo,
                "win_hi": w_hi,
                "verdict": verdict,
                "notes": notes,
            })

    # -------------------------------------------------------------------------
    # 5.1 正常态窗口（PASS_WINDOW）
    # -------------------------------------------------------------------------
    normal_defs = {
        "ID_0": ((math.inf, math.inf), tol_pair(R_ID_NOM, R_TOL_1PCT), "ID2/ID1/ID0", "1.00kΩ±1%接GND"),
        "ID_1": (tol_pair(R_ID_NOM, R_TOL_1PCT), (math.inf, math.inf), "ID2/ID1/ID0", "1.00kΩ±1%接3V3"),
        "SKU_S": (tol_pair(R4_TOP_NOM, R_TOL_1PCT), tol_pair(R5_S_NOM, R_TOL_1PCT), "SKU", "R4=10.0kΩ/R5=3.30kΩ ±1%"),
        "SKU_L": (tol_pair(R4_TOP_NOM, R_TOL_1PCT), tol_pair(R5_L_NOM, R_TOL_1PCT), "SKU", "R4=10.0kΩ/R5=15.0kΩ ±1%"),
    }
    normal: Dict[str, Dict[str, Interval]] = {}
    wins: Dict[str, PinWindow] = {}
    for key, (rt, rb, pin, note) in normal_defs.items():
        normal[key] = sweep_pin(rt, rb)
        wins[key] = make_window(key, normal[key])
        assert inside_window(normal[key], wins[key]), f"{key} 未完全落入自身窗口"
        emit("PASS_WINDOW", key, pin, normal[key], wins[key], "PASS", note, include_hz=True)

    # 断言四类正常窗口两两严格无重叠，且核算净间隙
    ordered = ["ID_0", "SKU_S", "SKU_L", "ID_1"]
    window_gaps: Dict[str, Tuple[float, float]] = {}
    for a, b in zip(ordered, ordered[1:]):
        g_pd = gap_1d(wins[a].pd_lo, wins[a].pd_hi, wins[b].pd_lo, wins[b].pd_hi)
        g_pu = gap_1d(wins[a].pu_lo, wins[a].pu_hi, wins[b].pu_lo, wins[b].pu_hi)
        assert g_pd > 0.15 and g_pu > 0.15, f"{a} 与 {b} 窗口间隙不足"
        window_gaps[f"{a}<->{b}"] = (g_pd, g_pu)

    # -------------------------------------------------------------------------
    # 5.2 开路与反插专用诊断窗口（DIAG_WINDOW）
    # -------------------------------------------------------------------------
    res_open = sweep_pin((math.inf, math.inf), (math.inf, math.inf))
    for w in wins.values():
        assert not overlaps_window(res_open, w), "开路态不得与任何合法窗口重叠"
    open_diag_win = PinWindow("PIN_OPEN", 0.000, 0.025, 0.880, 1.000, 0.855, 1.000)
    assert inside_window(res_open, open_diag_win)
    emit("DIAG_WINDOW", "PIN_OPEN", "IDx/SKU", res_open, open_diag_win, "FAULT_OPEN", "引脚开路/断线/电阻全漏装诊断区")

    # 180° 反插（J1.1<->8 GND, 2<->7 3V3, 3(ID2)<->6(SKU), 4(ID1)<->5(ID0)）
    for btype, stype in (("A", "S"), ("A", "L"), ("B", "S"), ("B", "L")):
        id2, _, _ = BOARD_IDS[btype]
        res_jig_id2 = normal["SKU_S" if stype == "S" else "SKU_L"]
        res_jig_sku = normal["ID_1" if id2 else "ID_0"]
        assert not overlaps_window(res_jig_id2, wins["ID_0"])
        assert not overlaps_window(res_jig_id2, wins["ID_1"])
        assert not overlaps_window(res_jig_sku, wins["SKU_S"])
        assert not overlaps_window(res_jig_sku, wins["SKU_L"])
    emit("DIAG_WINDOW", "REV180_JIG_ID2_S", "JIG_ID2<-SKU(S)", normal["SKU_S"], wins["SKU_S"], "FAULT_REV180", "180°反插：JIG_ID2落入SKU_S窗且JIG_SKU落入ID窗")
    emit("DIAG_WINDOW", "REV180_JIG_ID2_L", "JIG_ID2<-SKU(L)", normal["SKU_L"], wins["SKU_L"], "FAULT_REV180", "180°反插：JIG_ID2落入SKU_L窗且JIG_SKU落入ID窗")

    # -------------------------------------------------------------------------
    # 5.3 核心故障校验（VERIFY_CHECK）：R4/R5 互换、错位插接、漏阻、BOM 混贴
    # -------------------------------------------------------------------------
    # (a) R4/R5 阻值互换
    swap_s = sweep_pin(tol_pair(R5_S_NOM, R_TOL_1PCT), tol_pair(R4_TOP_NOM, R_TOL_1PCT))   # 3.30k/10k
    swap_l = sweep_pin(tol_pair(R5_L_NOM, R_TOL_1PCT), tol_pair(R4_TOP_NOM, R_TOL_1PCT))   # 15.0k/10k
    for w in wins.values():
        assert not overlaps_window(swap_s, w), f"S型R4/R5互换竟与 {w.state_id} 重叠！"
        assert not overlaps_window(swap_l, w), f"L型R4/R5互换竟与 {w.state_id} 重叠！"
    gap_swap_l_to_s_pd = gap_1d(wins["SKU_S"].pd_lo, wins["SKU_S"].pd_hi, swap_l["PD"].meas_min, swap_l["PD"].meas_max)
    gap_swap_l_to_s_pu = gap_1d(wins["SKU_S"].pu_lo, wins["SKU_S"].pu_hi, swap_l["PU"].meas_min, swap_l["PU"].meas_max)
    gap_swap_l_to_l_pd = gap_1d(swap_l["PD"].meas_min, swap_l["PD"].meas_max, wins["SKU_L"].pd_lo, wins["SKU_L"].pd_hi)
    gap_swap_s_to_l_pd = gap_1d(wins["SKU_L"].pd_lo, wins["SKU_L"].pd_hi, swap_s["PD"].meas_min, swap_s["PD"].meas_max)
    gap_swap_s_to_l_pu = gap_1d(wins["SKU_L"].pu_lo, wins["SKU_L"].pu_hi, swap_s["PU"].meas_min, swap_s["PU"].meas_max)
    gap_swap_s_to_id1_pu = gap_1d(swap_s["PU"].meas_min, swap_s["PU"].meas_max, wins["ID_1"].pu_lo, wins["ID_1"].pu_hi)
    assert min(gap_swap_l_to_s_pd, gap_swap_l_to_s_pu, gap_swap_l_to_l_pd, gap_swap_s_to_l_pd, gap_swap_s_to_l_pu, gap_swap_s_to_id1_pu) > 0.08

    emit("VERIFY_CHECK", "SWAP_S_3k3_10k", "SKU", swap_s, None, "GUARANTEED_REJECT", "S型R4/R5贴反(上3.30k下10k)：距SKU_L与ID_1均严格分离")
    emit("VERIFY_CHECK", "SWAP_L_15k_10k", "SKU", swap_l, None, "GUARANTEED_REJECT", "L型R4/R5贴反(上15.0k下10k)：距SKU_S与SKU_L均严格分离")

    # (b) ±1 脚错位插接（板内反极性 -3.3 V）
    shift_p1_sku = sweep_pin((math.inf, math.inf), tol_pair(R_ID_NOM, R_TOL_1PCT), v_brd_vcc=0.0, v_brd_gnd=0.0)
    shift_m1_sku = sweep_pin((math.inf, math.inf), (0.0, 0.0))
    for w in (wins["SKU_S"], wins["SKU_L"]):
        assert not overlaps_window(shift_p1_sku, w)
        assert not overlaps_window(shift_m1_sku, w)
    emit("VERIFY_CHECK", "SHIFT_PLUS1_SKU", "JIG_SKU<-ID0(inv)", shift_p1_sku, None, "GUARANTEED_REJECT", "J1右错1脚：反极性-3.3V，SKU落入近0区必拒")
    emit("VERIFY_CHECK", "SHIFT_MINUS1_SKU", "JIG_SKU<-3V3(0V)", shift_m1_sku, None, "GUARANTEED_REJECT", "J1左错1脚：反极性-3.3V，SKU直连0V必拒")

    # (c) SKU 单阻漏装与短路
    dnp_cases = [
        ("SKU_DNP_R4_S", (math.inf, math.inf), tol_pair(R5_S_NOM, R_TOL_1PCT), "漏装R4(10k)，仅剩R5=3.30k到GND"),
        ("SKU_DNP_R4_L", (math.inf, math.inf), tol_pair(R5_L_NOM, R_TOL_1PCT), "漏装R4(10k)，仅剩R5=15.0k到GND"),
        ("SKU_DNP_R5", tol_pair(R4_TOP_NOM, R_TOL_1PCT), (math.inf, math.inf), "漏装R5，仅剩R4=10k到3V3"),
        ("SKU_SHORT_GND", tol_pair(R4_TOP_NOM, R_TOL_1PCT), (0.0, 0.0), "C_SKU短路或SKU对GND短路"),
        ("SKU_SHORT_VCC", (0.0, 0.0), tol_pair(R5_S_NOM, R_TOL_1PCT), "SKU对3V3短路"),
    ]
    for cid, rt, rb, note in dnp_cases:
        res = sweep_pin(rt, rb)
        assert not overlaps_window(res, wins["SKU_S"]) and not overlaps_window(res, wins["SKU_L"])
        emit("VERIFY_CHECK", cid, "SKU", res, None, "GUARANTEED_REJECT", note)

    # (d) BOM 内其他阻值混贴到 ID 脚的拦截边界校验
    id_bom_mix = [
        ("ID0_MIX_3k3", "IDx=0", (math.inf, math.inf), tol_pair(R5_S_NOM, R_TOL_1PCT), wins["ID_0"]),
        ("ID0_MIX_10k", "IDx=0", (math.inf, math.inf), tol_pair(R4_TOP_NOM, R_TOL_1PCT), wins["ID_0"]),
        ("ID0_MIX_15k", "IDx=0", (math.inf, math.inf), tol_pair(R5_L_NOM, R_TOL_1PCT), wins["ID_0"]),
        ("ID1_MIX_3k3", "IDx=1", tol_pair(R5_S_NOM, R_TOL_1PCT), (math.inf, math.inf), wins["ID_1"]),
        ("ID1_MIX_10k", "IDx=1", tol_pair(R4_TOP_NOM, R_TOL_1PCT), (math.inf, math.inf), wins["ID_1"]),
        ("ID1_MIX_15k", "IDx=1", tol_pair(R5_L_NOM, R_TOL_1PCT), (math.inf, math.inf), wins["ID_1"]),
    ]
    mix_verdicts: Dict[str, str] = {}
    for cid, pin, rt, rb, ref_w in id_bom_mix:
        res = sweep_pin(rt, rb)
        ov = overlaps_window(res, ref_w)
        verdict = "POSSIBLE_ESCAPE" if ov else "GUARANTEED_REJECT"
        mix_verdicts[cid] = verdict
        emit("VERIFY_CHECK", cid, pin, res, ref_w, verdict, f"BOM阻值混贴到{pin}校验")
    assert mix_verdicts["ID0_MIX_3k3"] == "POSSIBLE_ESCAPE"
    assert mix_verdicts["ID1_MIX_3k3"] == "POSSIBLE_ESCAPE"
    assert mix_verdicts["ID0_MIX_10k"] == "GUARANTEED_REJECT"
    assert mix_verdicts["ID0_MIX_15k"] == "GUARANTEED_REJECT"
    assert mix_verdicts["ID1_MIX_10k"] == "GUARANTEED_REJECT"
    assert mix_verdicts["ID1_MIX_15k"] == "GUARANTEED_REJECT"

    # -------------------------------------------------------------------------
    # 5.4 全板 KCL 校验：双 GND 全开路 / 双 3V3 全开路
    # -------------------------------------------------------------------------
    for vcc_ok, gnd_ok, tag in ((True, False, "FLOAT_GND"), (False, True, "FLOAT_3V3")):
        for btype, stype in (("A", "S"), ("A", "L"), ("B", "S"), ("B", "L")):
            for style in ("SIMULTANEOUS", "SEQUENTIAL"):
                caught = False
                for pin in ("ID2", "ID1", "ID0", "SKU"):
                    pds, pus, drs, dr_ms = [], [], [], []
                    for r_sc, r_p, r_in, vv, vf in itertools.product(
                        (0.99, 1.01), tol_pair(R_PULL_NOM, R_TOL_1PCT), R_IN_CORNERS,
                        (VCC_MIN, VCC_MAX), (LED_VF_MIN, LED_VF_MAX),
                    ):
                        m_pd = {p: "PD" if (style == "SIMULTANEOUS" or p == pin) else "HZ" for p in ("ID2", "ID1", "ID0", "SKU")}
                        m_pu = {p: "PU" if (style == "SIMULTANEOUS" or p == pin) else "HZ" for p in ("ID2", "ID1", "ID0", "SKU")}
                        s_pd = solve_board(btype, stype, m_pd, vcc_ok, gnd_ok, r_sc, r_p, r_in, vv, vf)
                        s_pu = solve_board(btype, stype, m_pu, vcc_ok, gnd_ok, r_sc, r_p, r_in, vv, vf)
                        vp, vu = s_pd[pin], s_pu[pin]
                        pds.append(vp)
                        pus.append(vu)
                        drs.append(vu - vp)
                        for e1, e2 in itertools.product((-RATIO_ERR, RATIO_ERR), (-RATIO_ERR, RATIO_ERR)):
                            dr_ms.append(clamp01(vu + e2) - clamp01(vp + e1))
                    res_p = {
                        "PD": Interval(min(pds), max(pds), clamp01(min(pds) - RATIO_ERR), clamp01(max(pds) + RATIO_ERR)),
                        "PU": Interval(min(pus), max(pus), clamp01(min(pus) - RATIO_ERR), clamp01(max(pus) + RATIO_ERR)),
                        "DELTA": Interval(min(drs), max(drs), min(dr_ms), max(dr_ms)),
                    }
                    pool = (wins["SKU_S"], wins["SKU_L"]) if pin == "SKU" else (wins["ID_0"], wins["ID_1"])
                    if not any(overlaps_window(res_p, w) for w in pool):
                        caught = True
                assert caught, f"{tag} {btype}-{stype} ({style}) 未必检！"

    # -------------------------------------------------------------------------
    # 5.5 临界逃逸边界计算（接触电阻、抬地、同比例缩放、ID 错阻）
    # -------------------------------------------------------------------------
    pt = eval_power_and_timing()
    i_max_a = pt["i_tot_max_mA"] / 1e3

    r_id0_esc = bisect_upper(
        lambda r: overlaps_window(sweep_pin((math.inf, math.inf), tol_pair(r, R_TOL_1PCT)), wins["ID_0"]),
        1_000.0, 10_000.0,
    )
    r_id1_esc = bisect_upper(
        lambda r: overlaps_window(sweep_pin(tol_pair(r, R_TOL_1PCT), (math.inf, math.inf)), wins["ID_1"]),
        1_000.0, 10_000.0,
    )
    k_s_min = 0.0 if overlaps_window(
        sweep_pin(tol_pair(R4_TOP_NOM * 0.001, R_TOL_1PCT), tol_pair(R5_S_NOM * 0.001, R_TOL_1PCT)), wins["SKU_S"]
    ) else bisect_lower(
        lambda k: overlaps_window(sweep_pin(tol_pair(R4_TOP_NOM * k, R_TOL_1PCT), tol_pair(R5_S_NOM * k, R_TOL_1PCT)), wins["SKU_S"]),
        0.001, 1.0,
    )
    k_s_max = bisect_upper(
        lambda k: overlaps_window(sweep_pin(tol_pair(R4_TOP_NOM * k, R_TOL_1PCT), tol_pair(R5_S_NOM * k, R_TOL_1PCT)), wins["SKU_S"]),
        1.0, 20.0,
    )
    k_l_min = bisect_lower(
        lambda k: overlaps_window(sweep_pin(tol_pair(R4_TOP_NOM * k, R_TOL_1PCT), tol_pair(R5_L_NOM * k, R_TOL_1PCT)), wins["SKU_L"]),
        0.001, 1.0,
    )
    k_l_max = bisect_upper(
        lambda k: overlaps_window(sweep_pin(tol_pair(R4_TOP_NOM * k, R_TOL_1PCT), tol_pair(R5_L_NOM * k, R_TOL_1PCT)), wins["SKU_L"]),
        1.0, 20.0,
    )
    rc_esc = {
        k: bisect_upper(lambda rc: overlaps_window(sweep_pin(rt, rb, r_c=rc), wins[k]), 0.0, 50_000.0)
        for k, (rt, rb, _, _) in normal_defs.items()
    }
    rgnd_esc = bisect_upper(
        lambda rg: overlaps_window(
            sweep_pin((math.inf, math.inf), tol_pair(R_ID_NOM, R_TOL_1PCT), v_brd_gnd=i_max_a * rg / VCC_MIN),
            wins["ID_0"],
        ),
        0.0, 100.0,
    )

    # -------------------------------------------------------------------------
    # 5.6 PD -> PU 时序与电容保持陷阱断言
    # -------------------------------------------------------------------------
    assert pt["err_l_pd_15ms"] < 1e-6
    assert pt["r_open_pd_40ms"] < 0.04
    assert pt["r_open_pu_50ms"] - RATIO_ERR > 0.880, "PD->PU(50ms)下双阻漏装+100nF必须进入开路诊断区"
    # 反向证明：误用 PU->PD 短等待会假通过 L 型窗口
    assert wins["SKU_L"].pu_lo <= pt["trap_pu"] <= wins["SKU_L"].pu_hi
    assert wins["SKU_L"].pd_lo <= pt["trap_pd"] <= wins["SKU_L"].pd_hi
    assert wins["SKU_L"].dr_lo <= pt["trap_dr"] <= wins["SKU_L"].dr_hi

    # -------------------------------------------------------------------------
    # 5.7 写出 windows.csv
    # -------------------------------------------------------------------------
    out_csv = Path(__file__).resolve().parent / "windows.csv"
    fields = [
        "group", "state_id", "pin", "mode",
        "r_true_min", "r_true_max", "r_meas_min", "r_meas_max",
        "win_lo", "win_hi", "verdict", "notes",
    ]
    with out_csv.open("w", newline="", encoding="utf-8") as fp:
        w = csv.DictWriter(fp, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    # -------------------------------------------------------------------------
    # 5.8 打印精炼自检报告
    # -------------------------------------------------------------------------
    print("=== 最终定型板（R4=10k, R5=3.30k/15.0k）最坏角落校验（理论推导，非实测） ===")
    print(f"已输出窗口表: {out_csv} ({len(rows)} 行)\n")

    print("[1] 可落地三维联合判定窗口（PD / PU / Δr，含 ±0.01 误差与 ±0.005 护边）")
    for k in ("ID_0", "ID_1", "SKU_S", "SKU_L"):
        r, wk = normal[k], wins[k]
        print(f"  {k:5s} | PD 真[{r['PD'].true_min:.4f},{r['PD'].true_max:.4f}] 窗[{wk.pd_lo:.3f},{wk.pd_hi:.3f}]"
              f" | PU 真[{r['PU'].true_min:.4f},{r['PU'].true_max:.4f}] 窗[{wk.pu_lo:.3f},{wk.pu_hi:.3f}]"
              f" | Δr 真[{r['DELTA'].true_min:.4f},{r['DELTA'].true_max:.4f}] 窗[{wk.dr_lo:.3f},{wk.dr_hi:.3f}]")
    print("  相邻窗口净间隙(PD / PU): " + ", ".join(f"{k}={v[0]:.3f}/{v[1]:.3f}" for k, v in window_gaps.items()))

    print("\n[2] R4/R5 阻值互换校验（100% 必拒）")
    print(f"  S贴反(3.30k/10k): PD[{swap_s['PD'].meas_min:.3f},{swap_s['PD'].meas_max:.3f}] PU[{swap_s['PU'].meas_min:.3f},{swap_s['PU'].meas_max:.3f}] "
          f"| 距SKU_L净隙 PD={gap_swap_s_to_l_pd:.3f}, PU={gap_swap_s_to_l_pu:.3f} | 距ID_1净隙 PU={gap_swap_s_to_id1_pu:.3f}")
    print(f"  L贴反(15.0k/10k): PD[{swap_l['PD'].meas_min:.3f},{swap_l['PD'].meas_max:.3f}] PU[{swap_l['PU'].meas_min:.3f},{swap_l['PU'].meas_max:.3f}] "
          f"| 距SKU_S净隙 PD={gap_swap_l_to_s_pd:.3f}, PU={gap_swap_l_to_s_pu:.3f} | 距SKU_L净隙 PD={gap_swap_l_to_l_pd:.3f}")

    print("\n[3] 临界逃逸边界（超出必检，以内存在盲区）")
    print(f"  ID 错阻上限: ID_0 <= {r_id0_esc:.1f} Ω, ID_1 <= {r_id1_esc:.1f} Ω "
          f"(BOM中 10k/15k 混贴必检；3.30k 混贴存在边角逃逸风险)")
    print(f"  SKU 同比例缩放逃逸倍数: S型 k∈[{k_s_min:.3f},{k_s_max:.3f}], L型 k∈[{k_l_min:.3f},{k_l_max:.3f}]")
    print("  信号针接触电阻 Rc 上限: " + ", ".join(f"{k}<={v:.0f}Ω" for k, v in rc_esc.items()))
    print(f"  共享地阻 R_GND 上限(ID_0): <= {rgnd_esc:.2f} Ω (@I_max={pt['i_tot_max_mA']:.2f}mA, VCC=3.135V)")

    print("\n[4] 电流预算与 PD -> PU 时序校验")
    print(f"  整板稳态电流: {pt['i_tot_min_mA']:.2f} ~ {pt['i_tot_max_mA']:.2f} mA (标称 {pt['i_tot_nom_l_mA']:.2f}~{pt['i_tot_nom_s_mA']:.2f} mA; 建议限流15~20mA, 电流窗0.80~3.00mA)")
    print(f"  最慢正常板(L型) τ_HZ={pt['tau_l_hz_ms']:.3f}ms, τ_pull={pt['tau_l_pull_ms']:.3f}ms; 上电(<0.001)需 {pt['t_l_pwrup_1e3_ms']:.2f}ms, 切换需 {pt['t_l_sw_1e3_ms']:.2f}ms")
    print(f"  双阻漏装+100nF: τ_open_max={pt['tau_open_pd_max_ms']:.2f}ms; PD->PU 时序(PD>=15ms/复测>=40ms, PU>=50ms)在50ms达 r_PU={pt['r_open_pu_50ms']:.4f} (>0.880必检)")
    print(f"  反例警报(严禁先PU后PD短等): PU=9.8ms({pt['trap_pu']:.4f}) -> PD=1.0ms({pt['trap_pd']:.4f}, Δr={pt['trap_dr']:.4f}) 会落入SKU_L窗假通过！")
    print("\n[OK] 全部断言自检通过（理论推导，非实测）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
