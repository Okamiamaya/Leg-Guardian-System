"""AI 模型訓練流程：合成資料（預訓練）＋治療師標記的真實資料（權重較高）。

合成資料的「答案」來自產生器注入的問題（不是規則判斷），因此 AI 與規則是兩條獨立的判讀路線。
真實資料越多，合成資料權重越低，最後以真實資料為主。
"""
from __future__ import annotations

import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from .. import features as F
from .. import synthetic as S
from ..config import SETTINGS, DATA_DIR
from . import rules
from .model import MultiLabelLogReg, evaluate

LABELS = S.PROBLEMS
CACHE = DATA_DIR / "synthetic_features.npz"


def _one(seed: int):
    rng = np.random.default_rng(seed)
    person = S.Person.random(rng)
    base = S.healthy_baseline_rms(person, np.random.default_rng(seed + 10_000_000))
    spec = S.random_spec(rng)
    rec, truth = S.generate(person, spec, rng)
    f = F.extract(rec, SETTINGS["placements"]["single_leg"], {"ag_rms": base})["features"]
    y = [1 if p in truth["problems"] else 0 for p in LABELS]
    return F.ml_vector(f), y, f


def synthetic_dataset(n: int = 1200, seed0: int = 1000, workers: int = 4, use_cache: bool = True):
    if use_cache and CACHE.exists():
        d = np.load(CACHE, allow_pickle=True)
        if len(d["X"]) >= n:
            return d["X"][:n], d["Y"][:n], list(d["F"][:n])
    seeds = range(seed0, seed0 + n)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        res = list(ex.map(_one, seeds, chunksize=16))
    X = np.array([r[0] for r in res])
    Y = np.array([r[1] for r in res])
    Fs = [r[2] for r in res]
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(CACHE, X=X, Y=Y, F=np.array(Fs, dtype=object))
    return X, Y, Fs


def rule_matrix(Fs: list[dict]) -> np.ndarray:
    P = np.zeros((len(Fs), len(LABELS)))
    for i, f in enumerate(Fs):
        r = rules.evaluate(f, SETTINGS["rules"], {"has_baseline": True})
        for j, l in enumerate(LABELS):
            P[i, j] = r.get(l, {}).get("p", 0.0)
    return P


def train(store=None, n_synth: int = 1200, real_weight: float = 5.0, log=print) -> MultiLabelLogReg:
    t0 = time.time()
    X, Y, Fs = synthetic_dataset(n_synth)
    w = np.ones(len(X))
    n_real = 0
    if store is not None:
        lab = store.labeled_sessions()
        if lab:
            Xr = np.array([F.ml_vector(s["features"]) for s in lab])
            Yr = np.array([[1 if l in s["labels"] else 0 for l in LABELS] for s in lab])
            n_real = len(lab)
            # 真實資料越多，合成資料越不重要
            w_syn = max(0.2, 1.0 - n_real / 300)
            X, Y = np.vstack([X, Xr]), np.vstack([Y, Yr])
            w = np.concatenate([w * w_syn, np.full(n_real, real_weight)])
            Fs = Fs + [s["features"] for s in lab]

    # 80/20 切分評估（固定亂數種子，可重現）
    idx = np.random.default_rng(0).permutation(len(X))
    cut = int(0.8 * len(X))
    tr, te = idx[:cut], idx[cut:]
    m = MultiLabelLogReg(LABELS).fit(X[tr], Y[tr], w[tr])
    P_ml = m.predict_proba(X[te])
    P_rule = rule_matrix([Fs[i] for i in te])
    wf = SETTINGS["fusion"]["ml_weight_min"]
    metrics = {"ml": evaluate(Y[te], P_ml, LABELS), "rule": evaluate(Y[te], P_rule, LABELS),
               "fused": evaluate(Y[te], (1 - wf) * P_rule + wf * P_ml, LABELS)}

    final = MultiLabelLogReg(LABELS).fit(X, Y, w)       # 用全部資料重訓
    final.meta = {"trained_at": time.strftime("%Y-%m-%d %H:%M"), "n_synthetic": int(n_synth), "n_real": n_real,
                  "holdout": metrics, "seconds": round(time.time() - t0, 1),
                  "note": "合成資料預訓練；真實資料不足前，判讀以規則為主（權重見 fusion）。"}
    log(f"trained in {final.meta['seconds']} s, n_synth={n_synth}, n_real={n_real}")
    return final
