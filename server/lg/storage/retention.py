"""分層保留（壓縮空間）：依「重要性 × 時間衰減」決定原始訊號要保留多細。

    保留分數 = importance × 0.5 ^ (年齡天數 / half_life)
    importance 起始 1；異常（黃／紅燈）+1.5；治療師標記 +2；基準建立期 +1；釘選 +5

    年齡 < raw_full_days                      → 一律保留完整原始訊號
    分數 < retention_raw_threshold           → tier 0 → tier 1（只留 50 Hz 包絡線＋傾角）
    分數 < retention_env_threshold 或過期     → tier 1 → tier 2（只留特徵；圖表曲線也移除）
被治療師標記的量測永遠不降到 tier 2（之後重新訓練 AI 需要）。
"""
from __future__ import annotations

import json
import time

from .. import dsp
from .db import Store, dumps

DAY = 86400.0


def retention_score(importance: float, age_days: float, half_life_days: float) -> float:
    return importance * 0.5 ** (age_days / half_life_days)


def _downgrade_to_env(store: Store, sid: int, env_fs: int):
    raw = store.get_raw(sid)
    if "emg" not in raw:
        return 0
    emg = raw["emg"]
    env = dsp.envelope_lp(dsp.clean_emg(emg["data"], emg["fs"]), emg["fs"])
    env_ds = env[:: int(emg["fs"] // env_fs)]
    blobs = {"env": {"data": env_ds, "fs": env_fs, "scale": 0.1, "t0_us": emg["t0_us"]}}
    if "imu" in raw:
        imu = raw["imu"]
        ang = imu["data"][:, 6] / 100.0        # imu 欄位：ax ay az(mg) gx gy gz(0.1°/s) angle(0.01°)
        step = max(1, int(imu["fs"] // 25))
        blobs["angle"] = {"data": ang[::step], "fs": imu["fs"] / step, "scale": 0.1,
                          "t0_us": imu["t0_us"]}
    with store.lock:
        store.db.execute("DELETE FROM raw_blobs WHERE session_id=?", (sid,))
        store._put_raw(sid, blobs)
        store.db.commit()
    return 1


def _downgrade_to_features(store: Store, sid: int):
    with store.lock:
        store.db.execute("DELETE FROM raw_blobs WHERE session_id=?", (sid,))
        r = store.db.execute("SELECT result_json FROM sessions WHERE id=?", (sid,)).fetchone()
        res = json.loads(r["result_json"]) if r and r["result_json"] else {}
        res.pop("series", None)          # 曲線也移除，只留數字
        store.db.execute("UPDATE sessions SET raw_tier=2, raw_bytes=0, result_json=? WHERE id=?", (dumps(res), sid))
        store.db.commit()


def compact(store: Store, cfg: dict, now: float | None = None) -> dict:
    """執行一次壓縮整理，回傳處理數量與節省的位元組。"""
    now = now or time.time()
    st = cfg["storage"]
    hl = st["half_life_days"]
    before = store.stats()
    with store.lock:
        rows = store.db.execute(
            "SELECT id, started_at, importance, pinned, raw_tier, labels_json FROM sessions WHERE raw_tier < 2").fetchall()
    n_env = n_feat = 0
    for r in rows:
        age = (now - r["started_at"]) / DAY
        if age < st["raw_full_days"]:
            continue
        imp = r["importance"] + (5 if r["pinned"] else 0)
        score = retention_score(imp, age, hl)
        labeled = r["labels_json"] is not None
        if r["raw_tier"] == 0 and score < st["retention_raw_threshold"]:
            n_env += _downgrade_to_env(store, r["id"], st["env_fs"])
        if not labeled and (score < st["retention_env_threshold"] or age > st["env_keep_days"]):
            _downgrade_to_features(store, r["id"])
            n_feat += 1
    if n_env or n_feat:
        with store.lock:
            store.db.execute("VACUUM")
    after = store.stats()
    return {"to_envelope": n_env, "to_features": n_feat,
            "db_bytes_before": before["db_bytes"], "db_bytes_after": after["db_bytes"]}
