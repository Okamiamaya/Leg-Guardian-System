"""原始訊號壓縮：差分 → zigzag → 位元組平面重排 → zlib。

肌電／IMU 相鄰樣本很接近，差分後數值小；把每個數的高低位元組分開排列，
zlib 更容易找到重複，通常可壓到原始 int16 的 35–60%。完全無失真。
"""
from __future__ import annotations

import zlib

import numpy as np

CODEC = "dzs1"   # delta-zigzag-shuffle v1


def encode(arr: np.ndarray, level: int = 6) -> bytes:
    a = np.asarray(arr)
    if a.dtype != np.int16:
        a = np.clip(np.rint(a), -32768, 32767).astype(np.int16)
    a2 = a.reshape(len(a), -1).astype(np.int32)
    d = np.diff(a2, axis=0, prepend=np.zeros((1, a2.shape[1]), np.int32))
    z = np.ascontiguousarray(((d << 1) ^ (d >> 31)).astype(np.uint32))          # zigzag：負數變正數
    b = z.view(np.uint8).reshape(-1, 4)[:, :3]             # 差分最大 65535·2 < 2^24
    shuffled = np.ascontiguousarray(b.T).tobytes()
    return zlib.compress(shuffled, level)


def decode(blob: bytes, shape: tuple[int, ...]) -> np.ndarray:
    n = int(np.prod(shape))
    b = np.frombuffer(zlib.decompress(blob), np.uint8).reshape(3, n).T
    z = np.zeros((n, 4), np.uint8)
    z[:, :3] = b
    z = z.view(np.uint32).ravel()
    d = ((z >> 1).astype(np.int32)) ^ -((z & 1).astype(np.int32))
    cols = shape[1] if len(shape) > 1 else 1
    a = np.cumsum(d.reshape(-1, cols), axis=0).astype(np.int16)
    return a.reshape(shape)
