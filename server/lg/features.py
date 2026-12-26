"""從一次量測（Recording）萃取每次起立與整次量測的特徵。"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import dsp, motion
from .config import SETTINGS

# ML 使用的特徵（全部是「無因次或相對值」，避免受電極阻抗、體型影響）
ML_FEATURES = [
    "sts5_time", "rise_time_med", "rise_time_cv", "peak_rate_med", "ldlj_med", "vel_peaks_med",
    "ag_rel", "ag_share", "cci_rise", "ag_onset_ms", "an_minus_ag_onset_ms",
    "ag_mdf_slope_pct", "ag_rms_slope_pct", "rise_slope_pct", "quality_frac",
]


@dataclass
class Recording:
    """一次量測的原始資料（伺服器收完封包後組成）。"""
    fs_emg: float
    emg_uv: np.ndarray              # (N, C)
    emg_t0_us: int
    fs_imu: float
    acc_g: np.ndarray               # (M, 3)
    gyr_dps: np.ndarray             # (M, 3)
    imu_t0_us: int
    sat_mask: np.ndarray | None = None    # (N, C) bool
    cal: dict = field(default_factory=dict)
    lost_frac: float = 0.0
    gap_mask: np.ndarray | None = None   # (N,) True＝該樣本因掉包而缺漏（補 0）

    @property
    def duration_s(self) -> float:
        return len(self.emg_uv) / self.fs_emg


def _roles(placement: list[dict]) -> tuple[int, int | None, str]:
    """回傳（主動肌通道, 拮抗肌或對側通道, 模式）。"""
    muscles = [p["muscle"] for p in placement]
    if muscles.count("VL") >= 2:
        return 0, 1, "bilateral"
    ag = muscles.index("VL") if "VL" in muscles else 0
    an = next((i for i, m in enumerate(muscles) if i != ag), None)
    return ag, an, "single_leg"


def extract(rec: Recording, placement: list[dict], baseline: dict | None = None,
            cfg: dict | None = None) -> dict:
    """主要入口：Recording → 特徵字典。baseline 為個人基準（加權平均），可為 None。"""
    cfg = cfg or SETTINGS
    d, q = cfg["dsp"], cfg["quality"]
    fs, fi = rec.fs_emg, rec.fs_imu
    n_ch = rec.emg_uv.shape[1]
    ag, an, mode = _roles(placement[:n_ch])

    # 1) 肌電清理與包絡線
    emg = dsp.clean_emg(rec.emg_uv.astype(float), fs, d["band_low_hz"], d["band_high_hz"], d["mains_hz"])
    env = dsp.envelope_lp(emg, fs, d["env_lp_hz"])
    # 起點偵測用的包絡（TKEO 只用來找 onset，其餘特徵仍用 env）
    use_tkeo = d.get("onset_method", "linear") == "tkeo"
    if use_tkeo:
        env_on, k_on = dsp.envelope_tkeo(emg, fs, d["onset_tkeo_lp_hz"]), d["onset_tkeo_h"]
    else:
        env_on, k_on = env, d["onset_k_sd"]

    # 2) 傾角（用原始 IMU 重算，與韌體同演算法）
    angle, rate = motion.tilt_from_imu(rec.acc_g, rec.gyr_dps, fi)
    reps = motion.segment_sts(angle, rate, fi, d["angle_stand_deg"], d["angle_sit_deg"],
                              d["motion_dps"], d["min_rep_s"])

    def imu2emg(i: int) -> int:
        t = rec.imu_t0_us + i * 1e6 / fi
        return int(np.clip(round((t - rec.emg_t0_us) * fs / 1e6), 0, len(emg) - 1))

    # 3) 靜息基準：第一次動作前（至少 0.5 秒），否則用校正值
    first = imu2emg(reps[0].motion_start) if reps else len(emg)
    rest_end = max(0, first - int(0.3 * fs))
    rest_sl = slice(0, rest_end) if rest_end > 0.5 * fs else slice(0, int(0.5 * fs))
    rest_rms = [dsp.rms(emg[rest_sl, c]) for c in range(n_ch)]
    if rec.cal.get("rest_rms_uv"):
        rest_rms = [min(r, c) if c > 0 else r for r, c in zip(rest_rms, rec.cal["rest_rms_uv"])]

    # 掉包缺口（前後各擴 15 ms，避開濾波暫態）
    if rec.gap_mask is not None and rec.gap_mask.any():
        k = int(0.015 * fs)
        bad = np.convolve(rec.gap_mask.astype(float), np.ones(2 * k + 1), mode="same") > 0
    else:
        bad = np.zeros(len(emg), bool)

    # 4) 每次起立
    rep_rows, prev_sit_end = [], 0
    for r in reps:
        m0 = imu2emg(r.motion_start)
        e0 = max(0, m0 - int(0.3 * fs))
        e1 = imu2emg(r.stand_reach)
        if e1 - e0 < int(0.2 * fs):
            continue
        rise = rate[r.motion_start:r.stand_reach + 1]
        row = {"idx": r.idx,
               "rise_time": (r.stand_reach - r.motion_start) / fi,
               "sit_time": ((r.sit_end - r.sit_start) / fi) if r.sit_end else None,
               "peak_rate": float(rise.max()),
               "ldlj": motion.ldlj(rise, fi),
               "vel_peaks": motion.count_velocity_peaks(rise, fi),
               "t_start": r.motion_start / fi, "t_stand": r.stand_reach / fi,
               "t_sit_end": (r.sit_end / fi) if r.sit_end else None,
               "ch": []}
        search_from = max(prev_sit_end, m0 - int(1.0 * fs))
        ok = ~bad[e0:e1]
        gap_frac = 1.0 - float(ok.mean())
        for c in range(n_ch):
            seg = emg[e0:e1, c][ok]
            sat = float(rec.sat_mask[e0:e1, c].mean()) if rec.sat_mask is not None else 0.0
            raw_seg = rec.emg_uv[e0:e1, c][ok].astype(float) - np.median(rec.emg_uv[:, c])
            qg = dsp.quality_gate(raw_seg, fs, rest_rms[c], sat, q)
            if gap_frac > q.get("max_gap_frac", 0.15):
                qg["pass"] = False
                qg["reasons"].append("packet_loss")
            qg["gap_frac"] = gap_frac
            mdf, mnf = dsp.spectrum_freqs(seg, fs)
            on = dsp.onset_index(env_on[:, c], fs, rest_sl, k_on, d["onset_min_ms"], search_from, walk_back=use_tkeo)
            on_ms = (on - m0) * 1000 / fs if on is not None and on <= e1 else None   # 站直後才啟動 → 視為偵測失敗
            row["ch"].append({"rms": dsp.rms(seg), "peak_env": float(env[e0:e1, c].max()),
                              "mdf": mdf, "mnf": mnf, "onset_ms": on_ms, "quality": qg})
        if an is not None and mode == "single_leg":
            row["cci"] = dsp.cci(env[e0:e1, ag], env[e0:e1, an])   # µV 包絡線：兩通道同型電極、同增益
        prev_sit_end = imu2emg(r.sit_end) if r.sit_end else 0
        rep_rows.append(row)

    return _aggregate(rec, rep_rows, reps, fi, ag, an, mode, rest_rms, baseline, cfg, angle, env)


def _med(vals):
    v = [x for x in vals if x is not None and np.isfinite(x)]
    return float(np.median(v)) if v else float("nan")


def _aggregate(rec, rows, reps, fi, ag, an, mode, rest_rms, baseline, cfg, angle, env) -> dict:
    q = cfg["quality"]
    q_pass = [all(c["quality"]["pass"] for c in r["ch"]) for r in rows]
    gr = [r for r, ok in zip(rows, q_pass) if ok]
    use = gr if len(gr) >= cfg["session"]["min_reps_for_analysis"] else []

    def per_rep(ch: int, key: str) -> list:
        return [r["ch"][ch][key] for r in use]

    nan = float("nan")
    single = mode == "single_leg"
    ag_rms = _med(per_rep(ag, "rms"))
    an_rms = _med(per_rep(an, "rms")) if an is not None else nan
    ag_onset = _med(per_rep(ag, "onset_ms"))
    rise_med = _med([r["rise_time"] for r in rows])
    base_ag = (baseline or {}).get("ag_rms")
    f = {
        "n_reps": len(rows),
        "sts5_time": motion.sts5_time(reps, fi, cfg["session"]["sts5_target_reps"]) or nan,
        "rise_time_med": rise_med,
        "rise_time_cv": float(np.std([r["rise_time"] for r in rows]) / max(rise_med, 1e-6)) if len(rows) >= 2 else nan,
        "peak_rate_med": _med([r["peak_rate"] for r in rows]),
        "ldlj_med": _med([r["ldlj"] for r in rows]),
        "vel_peaks_med": _med([r["vel_peaks"] for r in rows]),
        "ag_rms": ag_rms,
        "an_rms": an_rms,
        "ag_rel": ag_rms / base_ag if base_ag and np.isfinite(ag_rms) else 1.0,
        "ag_share": ag_rms / (ag_rms + an_rms) if single and np.isfinite(an_rms) else nan,
        "cci_rise": _med([r.get("cci") for r in use]) if single else nan,
        "ag_onset_ms": ag_onset,
        "an_minus_ag_onset_ms": _med(per_rep(an, "onset_ms")) - ag_onset if an is not None and single else nan,
        "ag_mdf_med": _med(per_rep(ag, "mdf")),
        "ag_mdf_slope_pct": dsp.slope_pct(per_rep(ag, "mdf")),
        "ag_rms_slope_pct": dsp.slope_pct(per_rep(ag, "rms")),
        "rise_slope_pct": dsp.slope_pct([r["rise_time"] for r in rows]),
        "quality_frac": float(np.mean(q_pass)) if q_pass else 0.0,
        "symmetry_index": dsp.symmetry_index(ag_rms, an_rms) if mode == "bilateral" else nan,
    }
    contact = [dsp.contact_grade(r, q) for r in rest_rms]
    fail_reasons = sorted({x for r in rows for c in r["ch"] for x in c["quality"]["reasons"]})
    return {
        "mode": mode, "roles": {"agonist": ag, "antagonist": an},
        "features": {k: (None if isinstance(v, float) and not np.isfinite(v) else v) for k, v in f.items()},
        "reps": rows,
        "quality": {"rep_pass": q_pass, "contact": contact, "rest_rms_uv": rest_rms,
                    "reasons": fail_reasons, "lost_frac": rec.lost_frac},
        "series": _series(rec, angle, env, fi),
    }


def _series(rec, angle, env, fi, out_fs=25) -> dict:
    """給 App 畫圖用的降取樣曲線（25 Hz）。"""
    step_i = max(1, int(fi / out_fs))
    step_e = max(1, int(rec.fs_emg / out_fs))
    return {"fs": out_fs,
            "angle": np.round(angle[::step_i], 1).tolist(),
            "env": [np.round(env[::step_e, c], 1).tolist() for c in range(env.shape[1])]}


def ml_vector(features: dict) -> np.ndarray:
    """特徵字典 → ML 輸入向量（缺值以 NaN，模型端會補）。"""
    return np.array([np.nan if features.get(k) is None else float(features[k]) for k in ML_FEATURES])
