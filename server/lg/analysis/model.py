"""AI 模型：多標籤邏輯斯迴歸（純 numpy，免安裝額外套件、係數可解釋）。

- 每個問題代碼一個二元分類器，共用同一組標準化特徵。
- 支援樣本權重：合成資料權重低、治療師標記的真實資料權重高。
- 模型存成 JSON（含特徵平均／標準差、係數、訓練資料量、驗證成績），App 可顯示。
- 若未來資料量夠大，可在 fit() 換成梯度提升樹等模型，介面不變。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from ..features import ML_FEATURES


class MultiLabelLogReg:
    def __init__(self, labels: list[str], features: list[str] = ML_FEATURES, l2: float = 1.0):
        self.labels, self.features, self.l2 = list(labels), list(features), l2
        self.med = self.mu = self.sd = None
        self.W: np.ndarray | None = None     # (L, F)
        self.b: np.ndarray | None = None     # (L,)
        self.meta: dict = {}

    # ---- 前處理 ----
    def _prep(self, X: np.ndarray) -> np.ndarray:
        X = np.where(np.isnan(X), self.med, X)
        return (X - self.mu) / self.sd

    # ---- 訓練（每個標籤牛頓法 IRLS，收斂快、穩定）----
    def fit(self, X: np.ndarray, Y: np.ndarray, w: np.ndarray | None = None, iters: int = 30):
        X = np.asarray(X, float)
        Y = np.asarray(Y, float)
        w = np.ones(len(X)) if w is None else np.asarray(w, float)
        self.med = np.nanmedian(X, 0)
        self.med = np.where(np.isnan(self.med), 0, self.med)
        Xf = np.where(np.isnan(X), self.med, X)
        self.mu, self.sd = Xf.mean(0), Xf.std(0) + 1e-9
        Z = np.hstack([self._prep(X), np.ones((len(X), 1))])
        F = Z.shape[1]
        reg = self.l2 * np.eye(F)
        reg[-1, -1] = 0
        self.W, self.b = np.zeros((len(self.labels), F - 1)), np.zeros(len(self.labels))
        for j in range(len(self.labels)):
            beta = np.zeros(F)
            for _ in range(iters):
                p = 1 / (1 + np.exp(-np.clip(Z @ beta, -30, 30)))
                g = Z.T @ (w * (p - Y[:, j])) + reg @ beta
                H = (Z * (w * p * (1 - p))[:, None]).T @ Z + reg
                step = np.linalg.solve(H, g)
                beta -= step
                if np.abs(step).max() < 1e-6:
                    break
            self.W[j], self.b[j] = beta[:-1], beta[-1]
        return self

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        X = np.atleast_2d(np.asarray(X, float))
        return 1 / (1 + np.exp(-np.clip(self._prep(X) @ self.W.T + self.b, -30, 30)))

    def predict_one(self, x: np.ndarray) -> dict[str, float]:
        return {l: round(float(p), 3) for l, p in zip(self.labels, self.predict_proba(x)[0])}

    def explain(self, x: np.ndarray, label: str, top: int = 3) -> list[tuple[str, float]]:
        """單筆預測中，對某標籤貢獻最大的特徵（係數 × 標準化值）。"""
        j = self.labels.index(label)
        c = self._prep(np.atleast_2d(x))[0] * self.W[j]
        idx = np.argsort(-np.abs(c))[:top]
        return [(self.features[i], round(float(c[i]), 2)) for i in idx]

    # ---- 存取 ----
    def to_dict(self) -> dict:
        return {"type": "multilabel_logreg", "labels": self.labels, "features": self.features,
                "l2": self.l2, "med": self.med.tolist(), "mu": self.mu.tolist(), "sd": self.sd.tolist(),
                "W": self.W.tolist(), "b": self.b.tolist(), "meta": self.meta}

    @classmethod
    def from_dict(cls, d: dict) -> MultiLabelLogReg:
        m = cls(d["labels"], d["features"], d.get("l2", 1.0))
        m.med, m.mu, m.sd = (np.array(d[k]) for k in ("med", "mu", "sd"))
        m.W, m.b, m.meta = np.array(d["W"]), np.array(d["b"]), d.get("meta", {})
        return m

    def save(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> MultiLabelLogReg | None:
        if not path.exists():
            return None
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))


# ---------------------------------------------------------------------------
# 評估指標（不依賴 sklearn）
# ---------------------------------------------------------------------------
def auc(y: np.ndarray, s: np.ndarray) -> float:
    y, s = np.asarray(y), np.asarray(s)
    pos, neg = s[y == 1], s[y == 0]
    if len(pos) == 0 or len(neg) == 0:
        return float("nan")
    # Mann–Whitney U
    order = np.argsort(np.concatenate([pos, neg]))
    ranks = np.empty(len(order))
    ranks[order] = np.arange(1, len(order) + 1)
    return float((ranks[:len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def f1(y: np.ndarray, p: np.ndarray, thr: float = 0.5) -> float:
    yhat = (np.asarray(p) >= thr).astype(int)
    tp = int(((yhat == 1) & (y == 1)).sum())
    fp = int(((yhat == 1) & (y == 0)).sum())
    fn = int(((yhat == 0) & (y == 1)).sum())
    return float(2 * tp / (2 * tp + fp + fn)) if tp + fp + fn else float("nan")


def evaluate(Y: np.ndarray, P: np.ndarray, labels: list[str]) -> dict:
    return {l: {"auc": round(auc(Y[:, j], P[:, j]), 3), "f1": round(f1(Y[:, j], P[:, j]), 3),
                "n_pos": int(Y[:, j].sum())} for j, l in enumerate(labels)}
