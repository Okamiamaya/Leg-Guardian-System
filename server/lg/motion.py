"""動作（IMU）處理：姿態濾波的 Python 版（與韌體 attitude.h 相同演算法）＋起立坐下分段。"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.signal import find_peaks

from . import dsp

DEG2RAD = np.pi / 180


# ---------------------------------------------------------------------------
# 姿態濾波（逐點，與韌體一致，可用來交叉驗證或從原始 IMU 重算傾角）
# ---------------------------------------------------------------------------
class Biquad:
    """RBJ biquad（與 dsp_filters.h 相同係數與 DF2T 結構）。"""

    def __init__(self, b0, b1, b2, a0, a1, a2):
        self.b0, self.b1, self.b2 = b0 / a0, b1 / a0, b2 / a0
        self.a1, self.a2 = a1 / a0, a2 / a0
        self.z1 = self.z2 = 0.0

    @classmethod
    def lowpass(cls, fs, fc, q=0.70710678):
        w0 = 2 * np.pi * fc / fs
        c, al = np.cos(w0), np.sin(w0) / (2 * q)
        return cls((1 - c) / 2, 1 - c, (1 - c) / 2, 1 + al, -2 * c, 1 - al)

    @classmethod
    def highpass(cls, fs, fc, q=0.70710678):
        w0 = 2 * np.pi * fc / fs
        c, al = np.cos(w0), np.sin(w0) / (2 * q)
        return cls((1 + c) / 2, -(1 + c), (1 + c) / 2, 1 + al, -2 * c, 1 - al)

    @classmethod
    def notch(cls, fs, f0, q):
        w0 = 2 * np.pi * f0 / fs
        c, al = np.cos(w0), np.sin(w0) / (2 * q)
        return cls(1, -2 * c, 1, 1 + al, -2 * c, 1 - al)

    def process(self, x):
        y = self.b0 * x + self.z1
        self.z1 = self.b1 * x - self.a1 * y + self.z2
        self.z2 = self.b2 * x - self.a2 * y
        return y


def _unit(x: float, y: float, z: float) -> tuple[float, float, float]:
    n = math.sqrt(x * x + y * y + z * z)
    return (x / n, y / n, z / n) if n > 1e-9 else (0.0, 0.0, 1.0)


def up_vectors(acc_g: np.ndarray, gyr_dps: np.ndarray, fs: float, alpha=0.02, g_tol=0.15) -> np.ndarray:
    """重力向量互補濾波（逐點，與韌體 GravityComplementary 相同），回傳每點的向上單位向量。

    每一點都依賴前一點、無法向量化；三維運算直接用 Python 純量，比逐點呼叫 numpy 快約 10 倍。
    """
    acc = np.asarray(acc_g, float).tolist()
    turn = (np.asarray(gyr_dps, float) * DEG2RAD / fs).tolist()     # 每步轉動量（rad）
    x, y, z = _unit(*acc[0])               # 第一筆只初始化（與韌體相同）
    ups = [(x, y, z)]
    for (ax, ay, az), (wx, wy, wz) in zip(acc[1:], turn[1:]):
        px, py, pz = _unit(x + y * wz - z * wy, y + z * wx - x * wz, z + x * wy - y * wx)   # up + up×ω·dt
        dev = abs(math.sqrt(ax * ax + ay * ay + az * az) - 1.0)
        k = 0.0 if dev >= g_tol else alpha * (1 - dev / g_tol)
        ux, uy, uz = _unit(ax, ay, az)
        x, y, z = _unit(px * (1 - k) + ux * k, py * (1 - k) + uy * k, pz * (1 - k) + uz * k)
        ups.append((x, y, z))
    return np.array(ups)


def tilt_from_imu(acc_g: np.ndarray, gyr_dps: np.ndarray, fs: float, alpha=0.02, g_tol=0.15,
                  angle_lp_hz=5.0) -> tuple[np.ndarray, np.ndarray]:
    """重力向量互補濾波 → 相對參考姿勢（第 1 秒的平均姿態＝0°）的傾角（度）與角速度（度/秒）。"""
    ups = up_vectors(acc_g, gyr_dps, fs, alpha, g_tol)
    ref = np.array(_unit(*ups[:max(1, int(fs))].mean(0)))
    raw = np.degrees(np.arccos(np.clip(ups @ ref, -1, 1)))
    angle = dsp.lowpass(raw, fs, angle_lp_hz, order=2)
    rate = np.gradient(angle) * fs
    return angle, rate


# ---------------------------------------------------------------------------
# 起立坐下分段
# ---------------------------------------------------------------------------
@dataclass
class Rep:
    idx: int
    motion_start: int     # 大腿開始轉動（起身起點）
    stand_reach: int      # 到達站直（角速度回落）
    sit_start: int | None = None   # 開始坐下
    sit_end: int | None = None     # 坐回（傾角回到坐姿門檻以下並靜止）


def segment_sts(angle: np.ndarray, rate: np.ndarray, fs: float, stand_deg=60.0, sit_deg=10.0,
                motion_dps=15.0, min_rep_s=0.6) -> list[Rep]:
    """以遲滯狀態機找出每次起立坐下，並往前／往後找出動作真正的起訖點。"""
    reps: list[Rep] = []
    n = len(angle)
    state, i = "seated", 0
    while i < n:
        if state == "seated" and angle[i] > stand_deg:
            # 往回找動作起點：角速度最後一次低於門檻的位置
            j = i
            while j > 0 and not (rate[j] < motion_dps and angle[j] < sit_deg + 5):
                j -= 1
            if reps and reps[-1].sit_end is not None and j < reps[-1].sit_end:
                j = reps[-1].sit_end
            # 往後找站直：角速度回落到峰值的 10% 以下
            k = i
            peak = max(rate[j:i + 1].max(), motion_dps)
            while k < n - 1 and rate[k] > 0.1 * peak:
                k += 1
            reps.append(Rep(len(reps), j, k))
            state = "standing"
            i = k
        elif state == "standing" and angle[i] < sit_deg:
            r = reps[-1]
            # 往回找開始坐下的位置
            j = i
            while j > r.stand_reach and rate[j] < -motion_dps * 0.5:
                j -= 1
            k = i
            while k < n - 1 and abs(rate[k]) > motion_dps * 0.5:
                k += 1
            if (k - r.motion_start) / fs < min_rep_s:
                reps.pop()
            else:
                r.sit_start, r.sit_end = j, k
            state = "seated"
            i = k
        i += 1
    return reps


def sts5_time(reps: list[Rep], fs: float, n_target: int = 5) -> float | None:
    """第 1 次動作起點 → 第 n 次站直的時間（秒）；次數不足回傳 None。"""
    if len(reps) < n_target:
        return None
    return (reps[n_target - 1].stand_reach - reps[0].motion_start) / fs


def ldlj(velocity: np.ndarray, fs: float) -> float:
    """對數無因次急動度（Log Dimensionless Jerk），越接近 0 越平順。

    以角速度曲線計算：-ln( T³/v_peak² · ∫ (d²v/dt²)² dt )
    """
    v = np.asarray(velocity, float)
    if v.size < 10:
        return float("nan")
    T = v.size / fs
    vp = np.max(np.abs(v))
    if vp <= 1e-6:
        return float("nan")
    jerk = np.gradient(np.gradient(v) * fs) * fs
    dj = (T ** 3 / vp ** 2) * np.sum(jerk ** 2) / fs
    return float(-np.log(dj))


def count_velocity_peaks(velocity: np.ndarray, fs: float, min_prom_frac: float = 0.2) -> int:
    """起身過程中角速度的峰值個數（1＝一口氣站起；≥2＝中途停頓再起）。"""
    v = np.asarray(velocity, float)
    if v.size < 5 or v.max() <= 0:
        return 0
    peaks, _ = find_peaks(v, prominence=min_prom_frac * v.max(), distance=max(1, int(0.15 * fs)))
    return int(len(peaks))
