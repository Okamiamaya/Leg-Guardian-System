"""分析引擎：Recording → 特徵 → 規則＋AI 融合 → 發現、燈號、部位狀態、建議。"""
from __future__ import annotations

import time
from pathlib import Path

from .. import features as F
from ..config import SETTINGS, DATA_DIR, calibration_warnings
from . import advice, rules
from .model import MultiLabelLogReg

MODEL_PATH = DATA_DIR / "model.json"
TREND_METRICS = ["sts5_time", "ag_rms", "cci_rise", "ldlj_med", "rise_time_med"]
# 步驟 20 C1：綠燈不寫「正常」，寫「與基準相近」；建立中為灰燈
LEVEL_TEXT = {"green": "與基準相近", "yellow": "需要留意", "red": "建議諮詢治療師", "gray": "這次資料不完整",
              "building": "基準建立中"}


def personal_params(cfg: dict, stored: dict | None) -> dict:
    """預設值＋治療師設定的個人參數（只取允許的鍵、夾在範圍內）。"""
    out = {}
    for k, spec in cfg.get("personal_params", {}).items():
        v = (stored or {}).get(k, spec["default"])
        try:
            v = float(v)
        except (TypeError, ValueError):
            v = spec["default"]
        out[k] = min(spec["max"], max(spec["min"], v))
    return out


def status_of(label: str | None, level: str, codes_reported: set, f: dict, anchor: dict, cfg: dict, z_thr: float,
              severe_codes: set | None = None) -> dict:
    """步驟 20 C2：狀態＝初評標籤 × 變化方向。"""
    if not label:
        return {"key": "building", "text": "未初評：振幅類建立中，時序規則為初步結果", "label": None}
    if level == "building":
        return {"key": "building", "text": "基準建立中", "label": label}
    if label == "normal":
        worse = level in ("yellow", "red")
        return {"key": "worse" if worse else "maintain", "text": "惡化" if worse else "維持", "label": label}
    spec = cfg["error_labels"].get(label, {})
    m = spec.get("metric")
    a, x = anchor.get(m), f.get(m)
    z = None
    if a and x is not None:
        sd = max(a["sd"], abs(a["median"]) * 0.05, 1e-9) if m != "ag_onset_ms" else max(a["sd"], 25.0)
        z = (x - a["median"]) / sd
        if spec.get("better") == "down":
            z = -z                             # 正值＝變好
    name = spec.get("name", label)
    if z is not None and z >= z_thr and not (set(spec.get("codes", [])) & codes_reported):
        return {"key": "better", "text": f"改善（{label} {name}）", "label": label, "z": round(z, 2)}
    # 惡化：方向指標比錨點差，或出現「初評以外」的嚴重問題；初評的錯誤持續存在不算惡化
    other_severe = (severe_codes or set()) - set(spec.get("codes", []))
    if (z is not None and z <= -z_thr) or other_severe:
        return {"key": "worse", "text": f"惡化（{label} {name}）", "label": label, "z": None if z is None else round(z, 2)}
    return {"key": "persist", "text": f"持續 {label} {name}（請依練習方針）", "label": label,
            "z": None if z is None else round(z, 2)}


class Analyzer:
    def __init__(self, store=None, cfg: dict | None = None, model_path: Path = MODEL_PATH):
        self.store = store
        self.cfg = cfg or SETTINGS
        self.model_path = model_path
        self.model = MultiLabelLogReg.load(model_path)

    def reload_model(self):
        self.model = MultiLabelLogReg.load(self.model_path)

    def ml_weight(self) -> float:
        fz = self.cfg["fusion"]
        if not self.model:
            return 0.0
        n_real = self.model.meta.get("n_real", 0)
        return fz["ml_weight_min"] + (fz["ml_weight_max"] - fz["ml_weight_min"]) * min(1.0, n_real / fz["ml_full_at"])

    # ------------------------------------------------------------------
    def analyze(self, rec: F.Recording, user: dict, arm_support: int = 0, t: float | None = None) -> dict:
        cfg = self.cfg
        t = t or time.time()
        uid = user.get("id") if self.store else None
        min_q = cfg["quality"].get("min_session_quality", 0.6)
        placement = cfg["placements"].get(user.get("placement") or "single_leg", cfg["placements"]["single_leg"])
        base = self.store.baseline(uid, arm_support) if uid else {}
        # 基準期（A4）、初評（B1）、錨點（步驟 19）、個人參數（E2）——全部「以量測當時」為準（E5：調參只影響之後）
        # 沒有資料庫＝離線評估演算法（測試／訓練）：不套用基準期與初評閘門
        bstat = self.store.baseline_status(uid, t, min_q) if uid else {"phase": "offline", "ready": True, "valid_days": 0}
        assess = self.store.assessment_at(uid, t) if uid else None
        anchor = self.store.anchor(uid, t, min_q) if uid and bstat["ready"] else {}
        pp = personal_params(cfg, self.store.user_params(uid) if uid else {})
        z_thr = pp.get("z_threshold", cfg["rules"]["trend_z"])
        thr = {**cfg["rules"], "trend_z": z_thr,
               **{k: pp[k] for k in ("vl_onset_late_ms", "bf_minus_vl_onset_low_ms") if k in pp}}

        has_base = "ag_rms" in base and base["ag_rms"].n >= 3
        # nRMS 分母：有錨點用錨點（固定），否則用遞減基準
        ag_ref = anchor["ag_rms"]["median"] if "ag_rms" in anchor else base["ag_rms"].mean if has_base else None
        out = F.extract(rec, placement, {"ag_rms": ag_ref} if ag_ref else None, cfg)
        f = out["features"]

        trend_z = {}
        for m in TREND_METRICS:
            if m in base and f.get(m) is not None:
                z = base[m].z(f[m])
                if z is not None:
                    trend_z[m] = round(z, 2)

        # B3：振幅類只有「基準已建立＋有初評」才下結論
        label = (assess or {}).get("label")
        amp_ready = bool(bstat.get("ready")) and (bool(label) or not uid)
        amp_codes = set(cfg["rule_classes"]["amplitude"])
        timing_codes = set(cfg["rule_classes"]["timing"])
        ctx = {"has_baseline": has_base and amp_ready, "trend_z": trend_z, "min_quality_frac": min_q}
        r_scores = rules.evaluate(f, thr, ctx)
        emg_ok = (f.get("quality_frac") or 0) >= min_q

        m_scores, m_explain = {}, {}
        if self.model:
            x = F.ml_vector(f)
            m_scores = self.model.predict_one(x)
            for code in list(m_scores):
                if (code in rules.EMG_BASED and not emg_ok) or (code in amp_codes and not amp_ready):
                    m_scores.pop(code)
                elif code in rules.CATALOG and m_scores[code] >= 0.3:
                    m_explain[code] = self.model.explain(x, code)
        w = self.ml_weight()

        findings = []
        for code in rules.CATALOG:
            if code in amp_codes and not amp_ready:
                continue                                   # 振幅類：建立中，不下結論
            pr = r_scores.get(code, {}).get("p")
            pm = m_scores.get(code)
            if pr is None and pm is None:
                continue
            p = pr if pm is None else pm if pr is None else (1 - w) * pr + w * pm
            findings.append({"code": code, "name": rules.CATALOG[code]["name"],
                             "region": rules.CATALOG[code]["region"], "p": round(p, 3),
                             "p_rule": pr, "p_ml": pm,
                             "evidence": r_scores.get(code, {}).get("evidence", {}),
                             "ml_top": m_explain.get(code, []),
                             # B2：時序規則在基準建立前／未初評時標「初步」（切點【估計】待 T4′）
                             "preliminary": code in timing_codes and not amp_ready})
        findings.sort(key=lambda d: -d["p"])
        problems = [x for x in findings if x["p"] >= cfg["fusion"]["report_threshold"]]
        severe = [x for x in problems if x["p"] >= 0.8]

        complete = (f.get("n_reps") or 0) >= cfg["session"]["min_reps_for_analysis"]
        reported = problems if emg_ok else [
            {"code": "SIGNAL_QUALITY", "name": "肌電訊號品質不足", "region": None, "p": 1.0,
             "evidence": {"reasons": out["quality"]["reasons"], "通過比例": f.get("quality_frac")}}, *problems]
        risk = max([x["p"] for x in findings], default=0.0)
        f["risk"] = round(risk, 3)
        building = bstat.get("phase") in ("none", "familiarization", "building")
        if not complete:
            level = "gray"
        elif building:
            level = "building"                     # A4：有效天數不足 → 灰燈「基準建立中」
        elif severe:
            level = "red"
        elif problems:
            level = "yellow"
        else:
            level = "green"

        status = status_of(label, level, {x["code"] for x in problems}, f, anchor, cfg, z_thr, {x["code"] for x in severe})
        if status["key"] == "worse" and level == "green":
            level = "yellow"                       # C2：惡化至少黃燈
        elif status["key"] in ("persist", "better") and level == "red":
            level = "yellow"                       # 初評已知的錯誤仍在：依練習方針，不再每天亮紅燈

        regions = {}
        for reg, label_r in rules.REGIONS.items():
            ps = [x["p"] for x in findings if x["region"] == reg]
            if reg in ("front_thigh", "back_thigh") and not emg_ok:
                regions[reg] = {"label": label_r, "status": "unknown", "p": None}
                continue
            if not ps and reg in ("front_thigh", "back_thigh") and not amp_ready:
                regions[reg] = {"label": label_r, "status": "building", "p": None}
                continue
            p = max(ps) if ps else None
            st = "unknown" if p is None else "good" if p < 0.35 else "watch" if p < 0.6 else "attention"
            regions[reg] = {"label": label_r, "status": st, "p": p}

        few = not uid or self.store.count_sessions(uid) < 10       # 基準建立期的資料較重要，保留久一點
        importance = 1.0 + (1.5 if level in ("yellow", "red") else 0) + (1.0 if few else 0)

        return {
            "level": level, "level_text": LEVEL_TEXT[level], "risk": round(risk, 3),
            "features": f, "reps": out["reps"], "quality": out["quality"], "mode": out["mode"],
            "findings": reported, "scores": findings, "regions": regions, "trend_z": trend_z,
            "has_baseline": has_base, "ml_weight": round(w, 2),
            "baseline_status": bstat, "amp_ready": amp_ready, "status": status,
            "baseline_label": label, "params_used": pp,
            "anchor": {k: {"median": round(v["median"], 2), "sd": round(v["sd"], 2)} for k, v in anchor.items()},
            "calibration_warnings": calibration_warnings(cfg),
            "model": self.model.meta if self.model else None,
            "advice_elder": advice.build(reported, "elder"),
            "advice_therapist": advice.build(reported, "therapist", max_items=8),
            "series": out["series"], "importance": importance,
        }
