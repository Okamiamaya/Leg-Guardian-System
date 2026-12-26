"""規則式判讀：把每個「發力錯誤」寫成可解釋的門檻規則，輸出 0~1 的機率。

設計原則
- 每條規則一個函式，輸入特徵字典、回傳 (機率, 證據)；特徵缺值回傳 None（無法判斷）。
- 用 logistic 函數把「超過門檻多少」換成平滑機率，而不是硬切 0/1，方便與 AI 模型融合。
- 門檻全部在 config.py → rules，標示【估計】，待實測與物理治療師校準。
"""
from __future__ import annotations

import math
from typing import Callable

# 問題代碼 → 顯示名稱、身體部位
CATALOG = {
    "QUAD_UNDERUSE":   {"name": "大腿前側出力比自己的基準少", "region": "front_thigh"},
    "LATE_QUAD_ONSET": {"name": "起身時大腿前側太晚用力（借力）", "region": "front_thigh"},
    "COCONTRACTION":   {"name": "前後肌肉同時用力過多（僵硬）", "region": "back_thigh"},
    "HAMSTRING_FIRST": {"name": "大腿後側搶先用力（順序錯誤）", "region": "back_thigh"},
    "SLOW_STS":        {"name": "起立坐下速度偏慢", "region": "speed"},
    "JERKY":           {"name": "起身不流暢、中途停頓", "region": "knee_control"},
    "FATIGUE":         {"name": "連續動作容易疲勞", "region": "endurance"},
    "ASYMMETRY":       {"name": "左右腿出力不平均", "region": "front_thigh"},
}
REGIONS = {
    "front_thigh": "大腿前側（股四頭肌）",
    "back_thigh": "大腿後側（膕旁肌）",
    "knee_control": "膝蓋控制與平順度",
    "speed": "起立速度",
    "endurance": "肌耐力",
}


def sig(margin: float, scale: float) -> float:
    """margin > 0 代表超過門檻；scale 控制過渡的寬度。"""
    z = max(-30.0, min(30.0, margin / scale))
    return 1.0 / (1.0 + math.exp(-z))


def _v(f: dict, k: str):
    x = f.get(k)
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else float(x)


# ---------------------------------------------------------------------------
# 規則
# ---------------------------------------------------------------------------
def quad_underuse(f, t, ctx):
    ps, ev = [], {}
    rel, share = _v(f, "ag_rel"), _v(f, "ag_share")
    if ctx.get("has_baseline") and rel is not None:
        ps.append(sig(t["quad_rel_low"] - rel, 0.06)); ev["相對個人基準"] = round(rel, 2)
    if share is not None:
        ps.append(sig(t["quad_share_low"] - share, 0.03)); ev["前側占比"] = round(share, 2)
    return (max(ps), ev) if ps else None


def late_quad_onset(f, t, ctx):
    on = _v(f, "ag_onset_ms")
    if on is None:
        return None
    return sig(on - t["vl_onset_late_ms"], 25), {"前側啟動相對動作起點(ms)": round(on)}


def cocontraction(f, t, ctx):
    c = _v(f, "cci_rise")
    if c is None:
        return None
    return sig(c - t["cci_high"], 0.04), {"共同收縮指數CCI": round(c, 2)}


def hamstring_first(f, t, ctx):
    d = _v(f, "an_minus_ag_onset_ms")
    if d is None:
        return None
    return sig(t["bf_minus_vl_onset_low_ms"] - d, 25), {"後側−前側啟動差(ms)": round(d)}


def slow_sts(f, t, ctx):
    s = _v(f, "sts5_time")
    if s is None:
        return None
    p = sig(s - t["sts5_slow_s"], 0.8)
    z = ctx.get("trend_z", {}).get("sts5_time")
    if z is not None:                       # 和自己比明顯變慢也算
        p = max(p, sig(z - t["trend_z"], 0.4))
    return p, {"5次起立時間(秒)": round(s, 1), **({"相對自己z值": round(z, 1)} if z is not None else {})}


def jerky(f, t, ctx):
    l, pk = _v(f, "ldlj_med"), _v(f, "vel_peaks_med")
    ps, ev = [], {}
    if l is not None:
        ps.append(sig(t["ldlj_low"] - l, 0.4)); ev["平順度LDLJ"] = round(l, 1)
    if pk is not None:
        ps.append(sig(pk - (t["hesitation_peaks"] - 0.5), 0.15)); ev["起身停頓峰值數"] = pk
    return (max(ps), ev) if ps else None


def fatigue(f, t, ctx):
    m, r = _v(f, "ag_mdf_slope_pct"), _v(f, "rise_slope_pct")
    ps, ev = [], {}
    if m is not None:
        ps.append(sig(t["fatigue_mdf_slope_pct"] - m, 1.0)); ev["MDF每次變化%"] = round(m, 1)
    if r is not None:
        ps.append(sig(r - t["fatigue_rise_slope_pct"], 1.0)); ev["起身時間每次變化%"] = round(r, 1)
    return (sum(ps) / len(ps), ev) if ps else None


def asymmetry(f, t, ctx):
    si = _v(f, "symmetry_index")
    if si is None:
        return None
    return sig(si - t["asym_si"], 0.04), {"對稱指數SI": round(si, 2)}


RULES: dict[str, Callable] = {
    "QUAD_UNDERUSE": quad_underuse, "LATE_QUAD_ONSET": late_quad_onset,
    "COCONTRACTION": cocontraction, "HAMSTRING_FIRST": hamstring_first,
    "SLOW_STS": slow_sts, "JERKY": jerky, "FATIGUE": fatigue, "ASYMMETRY": asymmetry,
}
EMG_BASED = {"QUAD_UNDERUSE", "LATE_QUAD_ONSET", "COCONTRACTION", "HAMSTRING_FIRST", "ASYMMETRY"}


def evaluate(features: dict, thresholds: dict, ctx: dict | None = None) -> dict[str, dict]:
    """回傳 {代碼: {"p": 機率, "evidence": {...}}}；無法判斷的代碼不列出。"""
    ctx = ctx or {}
    emg_ok = (features.get("quality_frac") or 0) >= ctx.get("min_quality_frac", 0.6)
    out = {}
    for code, fn in RULES.items():
        if code in EMG_BASED and not emg_ok:
            continue
        r = fn(features, thresholds, ctx)
        if r is not None:
            out[code] = {"p": round(r[0], 3), "evidence": r[1]}
    return out
