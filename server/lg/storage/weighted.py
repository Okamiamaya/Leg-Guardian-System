"""時間衰減加權統計：新資料權重高、舊資料權重隨時間指數下降。

為什麼要這樣做？
- 長者狀況會慢慢改變，「個人基準」應該跟著最近的狀態走，但又不能被單次異常帶偏。
- 只存 5 個數字（mean, S, W, n, last_t）就能更新，不必每次重掃全部歷史 → O(1) 時間與空間。

數學（不等間隔的指數加權，West 1979 增量法）
    d   = 0.5 ** (Δt / half_life)          # 經過 Δt 天，舊資料權重乘上 d
    W   = W·d + w                          # 有效樣本數
    δ   = x − μ
    μ  += (w/W)·δ
    S   = S·d + w·δ·(x − μ_new)            # 加權平方和
    σ²  = S / W
另外加上「穩健化」：樣本數夠時先把 x 截在 μ ± 3σ，避免單次極端值拉動基準。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

DAY = 86400.0


@dataclass
class DecayStats:
    mean: float = 0.0
    s: float = 0.0
    w: float = 0.0
    n: int = 0
    last_t: float = 0.0

    def update(self, x: float, t: float, half_life_days: float, weight: float = 1.0) -> DecayStats:
        if x is None or not math.isfinite(x):
            return self
        if self.n == 0:
            self.mean, self.s, self.w, self.n, self.last_t = x, 0.0, weight, 1, t
            return self
        dt_days = max(0.0, (t - self.last_t) / DAY)
        d = 0.5 ** (dt_days / half_life_days)
        if self.n >= 5:                          # 穩健化：截尾
            sd = self.sd
            if sd > 0:
                x = min(max(x, self.mean - 3 * sd), self.mean + 3 * sd)
        self.w = self.w * d + weight
        delta = x - self.mean
        self.mean += weight / self.w * delta
        self.s = self.s * d + weight * delta * (x - self.mean)
        self.n += 1
        self.last_t = max(self.last_t, t)
        return self

    @property
    def var(self) -> float:
        return self.s / self.w if self.w > 0 else 0.0

    @property
    def sd(self) -> float:
        return math.sqrt(max(self.var, 0.0))

    def z(self, x: float, floor_frac: float = 0.05) -> float | None:
        """x 相對基準的 z 值；標準差下限＝平均的 5%（與 v3 MAD 下限一致）。"""
        if self.n < 3 or x is None or not math.isfinite(x):
            return None
        sd = max(self.sd, abs(self.mean) * floor_frac, 1e-9)
        return (x - self.mean) / sd
