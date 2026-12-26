"""肌電訊號處理函式（電腦端，零相位濾波，用於分析而非即時）。

每個函式只做一件事、輸入輸出都是 numpy 陣列，方便單元測試與重用。
"""
from __future__ import annotations

import numpy as np
from scipy import signal


# ---------------------------------------------------------------------------
# 濾波
# ---------------------------------------------------------------------------
def bandpass(x: np.ndarray, fs: float, lo: float = 20.0, hi: float = 450.0, order: int = 4) -> np.ndarray:
    """零相位 Butterworth 帶通；hi 自動限制在 0.45·fs 以下。"""
    hi = min(hi, 0.45 * fs)
    sos = signal.butter(order, [lo, hi], btype="bandpass", fs=fs, output="sos")
    return signal.sosfiltfilt(sos, x, axis=0)


def notch(x: np.ndarray, fs: float, f0: float = 60.0, q: float = 30.0, harmonics: int = 3) -> np.ndarray:
    """市電陷波（含諧波，超過 Nyquist 的自動略過）。"""
    y = x
    for k in range(1, harmonics + 1):
        f = f0 * k
        if f >= 0.45 * fs:
            break
        b, a = signal.iirnotch(f, q, fs)
        y = signal.filtfilt(b, a, y, axis=0)
    return y


def clean_emg(x: np.ndarray, fs: float, lo=20.0, hi=450.0, mains=60.0) -> np.ndarray:
    return bandpass(notch(x - np.median(x, axis=0), fs, mains), fs, lo, hi)


def envelope_lp(x: np.ndarray, fs: float, fc: float = 6.0) -> np.ndarray:
    """整流＋低通包絡線（線性包絡）。"""
    return np.maximum(lowpass(np.abs(x), fs, fc), 0)


def lowpass(x: np.ndarray, fs: float, fc: float, order: int = 4) -> np.ndarray:
    sos = signal.butter(order, fc, fs=fs, output="sos")
    return signal.sosfiltfilt(sos, x, axis=0)


def tkeo(x: np.ndarray) -> np.ndarray:
    """Teager–Kaiser 能量運算子 Ψ[x(n)] = x(n)² − x(n−1)·x(n+1)（頭尾補邊界值）。"""
    x = np.asarray(x, float)
    y = np.empty_like(x)
    y[1:-1] = x[1:-1] ** 2 - x[:-2] * x[2:]
    y[0], y[-1] = y[1], y[-2]
    return y


def envelope_tkeo(x: np.ndarray, fs: float, fc: float = 50.0) -> np.ndarray:
    """起點偵測專用包絡：帶通後訊號 → TKEO → 整流 → 低通（Solnik 2010）。

    只用來找 onset；RMS、CCI、MDF 仍用線性濾波後的訊號。
    """
    return np.maximum(lowpass(np.abs(tkeo(x)), fs, fc), 0)


# ---------------------------------------------------------------------------
# 特徵
# ---------------------------------------------------------------------------
def rms(x: np.ndarray) -> float:
    x = np.asarray(x, float)
    return float(np.sqrt(np.mean(x * x))) if x.size else 0.0


def spectrum_freqs(x: np.ndarray, fs: float) -> tuple[float, float]:
    """回傳（中位頻率 MDF, 平均頻率 MNF），Hz。"""
    x = np.asarray(x, float)
    if x.size < 64:
        return float("nan"), float("nan")
    nper = int(min(256, 2 ** int(np.log2(x.size))))
    f, p = signal.welch(x, fs, nperseg=nper, noverlap=nper // 2, detrend="constant")
    band = (f >= 20) & (f <= min(450, 0.45 * fs))
    f, p = f[band], p[band]
    tot = p.sum()
    if tot <= 0:
        return float("nan"), float("nan")
    c = np.cumsum(p)
    mdf = float(np.interp(tot / 2, c, f))
    mnf = float((f * p).sum() / tot)
    return mdf, mnf


def onset_index(env: np.ndarray, fs: float, base: slice, k: float = 3.0, min_ms: float = 25,
                search_from: int = 0, walk_back: bool = False) -> int | None:
    """肌肉啟動點：包絡線連續 min_ms 超過「基準平均 + k·SD」的第一點。

    env 可為線性包絡（k≈3）或 envelope_tkeo（k 即 Solnik 的 h，搭配 walk_back）。
    walk_back：超過門檻只用來「確認有出力」，再往回找包絡線最後一次不高於基準平均的位置當啟動點。
    TKEO 是能量（與振幅平方成正比），緩慢出力時很晚才超過高門檻，直接取第一點會系統性偏晚。
    """
    b = env[base]
    if b.size < 5:
        return None
    thr = b.mean() + k * b.std()
    above = env[search_from:] > thr
    need = max(1, int(min_ms * fs / 1000))
    if above.size < need:
        return None
    hits = np.flatnonzero(np.convolve(above, np.ones(need, int), "valid") == need)   # 每個視窗內超過門檻的點數
    if not hits.size:
        return None
    on = int(hits[0])
    if walk_back:
        rest = np.flatnonzero(env[search_from:search_from + on] <= b.mean())
        on = int(rest[-1]) + 1 if rest.size else 0
    return search_from + on


def cci(env_a: np.ndarray, env_b: np.ndarray) -> float:
    """共同收縮指數（Falconer & Winter）：2·Σmin(a,b) ÷ Σ(a+b)，0~1。

    輸入應已各自正規化（例如除以各自在本次量測的峰值）。
    """
    a, b = np.asarray(env_a, float), np.asarray(env_b, float)
    s = (a + b).sum()
    return float(2 * np.minimum(a, b).sum() / s) if s > 0 else float("nan")


def slope_pct(y: list[float] | np.ndarray) -> float:
    """線性迴歸斜率，以平均值的百分比表示（每一步 %）。"""
    y = np.asarray([v for v in y if np.isfinite(v)], float)
    if y.size < 3 or abs(y.mean()) < 1e-9:
        return float("nan")
    x = np.arange(y.size)
    s = np.polyfit(x, y, 1)[0]
    return float(100 * s / y.mean())


def symmetry_index(a: float, b: float) -> float:
    """對稱指數 |a-b| ÷ ((a+b)/2)。"""
    m = (a + b) / 2
    return float(abs(a - b) / m) if m > 0 else float("nan")


# ---------------------------------------------------------------------------
# 品質閘門
# ---------------------------------------------------------------------------
def spike_fraction(x: np.ndarray, fs: float, k: float = 10.0, win_ms: float = 50,
                   floor_uv: float = 300.0) -> float:
    """局部中位數突波偵測：|x| > k × 局部 |x| 中位數（且 > floor_uv）的比例。

    突波只有幾毫秒，不會改變 50 ms 視窗的中位數；真正的肌肉收縮則會同時抬高中位數。
    """
    ax = np.abs(np.asarray(x, float))
    n = max(3, int(win_ms * fs / 1000) | 1)
    med = signal.medfilt(ax, n)
    return float(np.mean((ax > k * med) & (ax > floor_uv)))


def mains_ratio(x: np.ndarray, fs: float, f0: float = 60.0) -> float:
    """60 Hz ±2 Hz 的功率占比。"""
    x = np.asarray(x, float)
    if x.size < 128:
        return 0.0
    nper = int(min(1024, 2 ** int(np.log2(x.size))))
    f, p = signal.welch(x, fs, nperseg=nper)
    tot = p[(f >= 10)].sum()
    band = p[(f >= f0 - 2) & (f <= f0 + 2)].sum()
    return float(band / tot) if tot > 0 else 0.0


def quality_gate(raw_uv: np.ndarray, fs: float, rest_rms_uv: float, sat_frac: float, q: dict) -> dict:
    """單一通道、單一片段的品質檢查。回傳 {'pass': bool, 'reasons': [...] , 指標...}"""
    reasons = []
    sp = spike_fraction(raw_uv, fs, q["spike_k"])
    mr = mains_ratio(raw_uv, fs)
    seg_rms = rms(raw_uv)
    snr = seg_rms / max(rest_rms_uv, 1e-3)
    if sat_frac > q["max_saturation_frac"]:
        reasons.append("saturation")
    if sp > q["max_spike_frac"]:
        reasons.append("spikes")
    if mr > q["max_mains_ratio"]:
        reasons.append("mains")
    if seg_rms < 1.0:
        reasons.append("flat")
    if snr < q["min_active_snr"]:
        reasons.append("low_snr")
    return {"pass": not reasons, "reasons": reasons, "spike_frac": sp, "mains_ratio": mr,
            "snr": snr, "sat_frac": sat_frac}


def contact_grade(rest_rms_uv: float, q: dict) -> str:
    """電極接觸等級（給 App 顯示）。"""
    if rest_rms_uv < q["rest_rms_good_uv"]:
        return "good"
    if rest_rms_uv < q["rest_rms_fair_uv"]:
        return "fair"
    return "poor"
