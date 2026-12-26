"""合成資料產生器：用來（1）在還沒有實機時測試整條管線、（2）預訓練 AI 模型、
（3）模擬裝置（tools/fake_device.py）送出逼真的封包。

所有輸出都是【模擬】，參數由團隊設定，不能當作臨床證據。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy import signal

from .config import SETTINGS
from .features import Recording, extract

PROBLEMS = ["QUAD_UNDERUSE", "COCONTRACTION", "LATE_QUAD_ONSET", "HAMSTRING_FIRST",
            "SLOW_STS", "JERKY", "FATIGUE"]


@dataclass
class Person:
    """一位虛擬受試者的「健康時」特性。"""
    vl_amp: float = 220.0         # 股外側肌起身時峰值 µV
    bf_ratio: float = 0.28        # 股二頭肌 ÷ 股外側肌
    rise_s: float = 1.0
    sit_s: float = 0.95
    mdf_scale: float = 1.0
    noise_uv: float = 4.0
    rng_seed: int = 0

    @classmethod
    def random(cls, rng: np.random.Generator) -> Person:
        return cls(vl_amp=rng.uniform(150, 300), bf_ratio=rng.uniform(0.18, 0.35),
                   rise_s=rng.uniform(0.8, 1.2), sit_s=rng.uniform(0.8, 1.1),
                   mdf_scale=rng.uniform(0.85, 1.15), noise_uv=rng.uniform(2.5, 6),
                   rng_seed=int(rng.integers(1 << 30)))


@dataclass
class SessionSpec:
    problems: set = field(default_factory=set)
    severity: float = 1.0            # 0~1 問題嚴重程度
    n_reps: int = 5
    mains_uv: float = 0.0            # 60 Hz 干擾振幅
    spikes: int = 0                  # 突波個數
    random_mount: bool = True        # 隨機穿戴方向


def _carrier(n: int, fs: float, scale: float, rng) -> np.ndarray:
    """帶限雜訊（模擬運動單位疊加），scale 越小頻譜越往低頻（疲勞）。"""
    lo, hi = 30 * scale, min(220 * scale, 0.45 * fs)
    sos = signal.butter(2, [lo, hi], btype="bandpass", fs=fs, output="sos")
    x = signal.sosfilt(sos, rng.standard_normal(n))
    return x / (np.std(x) + 1e-12)


def _bump(t: np.ndarray, t0: float, tpk: float, t1: float) -> np.ndarray:
    """平滑凸起：t0 起、tpk 峰、t1 結束（升降各用半個餘弦）。"""
    y = np.zeros_like(t)
    a = (t >= t0) & (t < tpk)
    y[a] = 0.5 - 0.5 * np.cos(np.pi * (t[a] - t0) / max(tpk - t0, 1e-3))
    b = (t >= tpk) & (t <= t1)
    y[b] = 0.5 + 0.5 * np.cos(np.pi * (t[b] - tpk) / max(t1 - tpk, 1e-3))
    return y


def _smoothstep(u):
    u = np.clip(u, 0, 1)
    return u * u * (3 - 2 * u)


def _rotation(rng) -> np.ndarray:
    q = rng.standard_normal(4)
    q /= np.linalg.norm(q)
    w, x, y, z = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def generate(person: Person, spec: SessionSpec, rng: np.random.Generator | None = None,
             fs_emg: int = 1000, fs_imu: int = 100) -> tuple[Recording, dict]:
    """產生一次 5 次起立坐下的量測。回傳（Recording, 真實參數）。"""
    rng = rng or np.random.default_rng()
    P, s = spec.problems, spec.severity
    rise = person.rise_s * (1 + 1.5 * s * ("SLOW_STS" in P))
    sit = person.sit_s * (1 + 0.7 * s * ("SLOW_STS" in P))
    hold, pause = rng.uniform(0.1, 0.25), rng.uniform(0.1, 0.25) + 0.6 * s * ("SLOW_STS" in P)
    vl_amp = person.vl_amp * (1 - (0.35 + 0.2 * s) * ("QUAD_UNDERUSE" in P))
    bf_ratio = person.bf_ratio if "COCONTRACTION" not in P else rng.uniform(0.7, 1.0)
    vl_on_true = rng.uniform(-0.28, -0.15) if "LATE_QUAD_ONSET" not in P else rng.uniform(0.02, 0.15) * (0.5 + s)
    bf_lead = rng.uniform(0.15, 0.30) if "HAMSTRING_FIRST" in P else rng.uniform(-0.15, -0.02)
    fat = "FATIGUE" in P
    jerky = "JERKY" in P

    # ---- 時間軸 ----
    t_rest = 2.0
    plan, t = [], t_rest
    for k in range(spec.n_reps):
        r = rise * (1 + (0.07 + 0.04 * s) * k * fat) * rng.uniform(0.95, 1.05)
        plan.append((t, r))
        t += r + hold
        if k < spec.n_reps - 1:
            t += sit + pause
    T = t + 1.5
    n_i, n_e = int(T * fs_imu), int(T * fs_emg)
    ti, te = np.arange(n_i) / fs_imu, np.arange(n_e) / fs_emg

    # ---- 大腿角度 ----
    stand = rng.uniform(78, 90)
    ang = np.zeros(n_i)
    for k, (t0, r) in enumerate(plan):
        u = (ti - t0) / r
        if jerky:  # 中途停頓：先到 35%，停一下再站起，並加上顫動
            up = 0.4 * _smoothstep(u / 0.4) + 0.6 * _smoothstep((u - 0.6) / 0.4)
        else:
            up = _smoothstep(u)
        seg = stand * up
        if k < spec.n_reps - 1:
            ts = t0 + r + hold
            seg = np.where(ti >= ts, stand * (1 - _smoothstep((ti - ts) / sit)), seg)
            m = (ti >= t0) & (ti < ts + sit)
        else:
            m = ti >= t0
        ang[m] = seg[m]
    if jerky:
        ang += 1.5 * np.sin(2 * np.pi * 5 * ti) * (ang > 5)
    th = np.radians(ang)
    thd = np.gradient(th) * fs_imu
    acc = np.stack([-np.sin(th), np.zeros_like(th), np.cos(th)], 1)
    acc[:, 0] += 0.25 * np.gradient(thd) * fs_imu / 9.81 * 0.3   # 切向加速度（小）
    gyr = np.stack([np.zeros_like(th), np.degrees(thd), np.zeros_like(th)], 1)
    acc += rng.normal(0, 0.01, acc.shape)
    gyr += rng.normal(0, 0.3, gyr.shape) + rng.normal(0, 0.5, 3)
    if spec.random_mount:
        R = _rotation(rng)
        acc, gyr = acc @ R.T, gyr @ R.T

    # ---- 肌電 ----
    emg = rng.normal(0, person.noise_uv, (n_e, 2))
    for k, (t0, r) in enumerate(plan):
        sc = person.mdf_scale * (1 - (0.05 + 0.03 * s) * k * fat)
        amp_k = 1 + (0.04 + 0.02 * s) * k * fat
        on_vl = t0 + vl_on_true
        on_bf = on_vl - bf_lead
        act_vl = _bump(te, on_vl, t0 + 0.45 * r, t0 + r + 0.25)
        act_bf = _bump(te, on_bf, t0 + (0.45 if "COCONTRACTION" in P else 0.7) * r, t0 + r + 0.25)
        if k < spec.n_reps - 1:  # 坐下（離心）較小
            ts = t0 + r + hold
            act_vl += 0.45 * _bump(te, ts, ts + 0.5 * sit, ts + sit)
            act_bf += 0.45 * bf_ratio * _bump(te, ts, ts + 0.5 * sit, ts + sit)
        emg[:, 0] += vl_amp * amp_k * act_vl * _carrier(n_e, fs_emg, sc, rng)
        emg[:, 1] += person.vl_amp * amp_k * bf_ratio * act_bf * _carrier(n_e, fs_emg, sc * 0.9, rng)

    if spec.mains_uv:
        emg += spec.mains_uv * np.sin(2 * np.pi * 60 * te)[:, None]
    for _ in range(spec.spikes):
        i = int(rng.integers(int(2.5 * fs_emg), n_e - 5))
        emg[i:i + 3, int(rng.integers(2))] += rng.choice([-1, 1]) * rng.uniform(2000, 4000)

    rec = Recording(fs_emg=fs_emg, emg_uv=np.clip(emg, -32768, 32767), emg_t0_us=0,
                    fs_imu=fs_imu, acc_g=acc, gyr_dps=gyr, imu_t0_us=0,
                    cal={"rest_rms_uv": [person.noise_uv, person.noise_uv]})
    truth = {"problems": sorted(P), "vl_amp": vl_amp, "bf_ratio": bf_ratio,
             "vl_onset_true_ms": vl_on_true * 1000, "rise_s": rise,
             "sts5_true": plan[-1][0] + plan[-1][1] - plan[0][0], "angle_true": ang}
    return rec, truth


def healthy_baseline_rms(person: Person, rng=None) -> float:
    """以同一人的健康量測估計「個人基準 VL RMS」（給合成訓練用）。"""
    rec, _ = generate(person, SessionSpec(), rng or np.random.default_rng(person.rng_seed))
    f = extract(rec, SETTINGS["placements"]["single_leg"])["features"]
    return f["ag_rms"]


def random_spec(rng: np.random.Generator, p_healthy: float = 0.35) -> SessionSpec:
    if rng.random() < p_healthy:
        return SessionSpec(severity=0.0)
    k = 1 if rng.random() < 0.7 else 2
    probs = set(rng.choice(PROBLEMS, size=k, replace=False).tolist())
    return SessionSpec(problems=probs, severity=float(rng.uniform(0.3, 1.0)))
