"""訓練 AI 模型並印出驗證成績。

用法：  python tools/train_model.py [--n 1200] [--no-cache]
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lg.analysis import training  # noqa: E402
from lg.analysis.engine import MODEL_PATH  # noqa: E402
from lg.config import SETTINGS, DATA_DIR  # noqa: E402
from lg.storage import Store  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=1200, help="合成量測筆數")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--no-db", action="store_true", help="不讀資料庫中治療師標記的資料")
    a = ap.parse_args()
    if a.no_cache and training.CACHE.exists():
        training.CACHE.unlink()
    store = None if a.no_db else Store(DATA_DIR / SETTINGS["storage"]["db_file"])
    m = training.train(store, a.n)
    m.save(MODEL_PATH)
    print(f"\n模型已存到 {MODEL_PATH}")
    print(f"{'問題':18s} {'規則 AUC/F1':>14s} {'AI AUC/F1':>14s} {'融合 AUC/F1':>14s}  陽性數")
    h = m.meta["holdout"]
    for l in training.LABELS:
        r, ml, fu = h["rule"][l], h["ml"][l], h["fused"][l]
        print(f"{l:18s} {r['auc']:>6.3f}/{r['f1']:<6.3f} {ml['auc']:>6.3f}/{ml['f1']:<6.3f} "
              f"{fu['auc']:>6.3f}/{fu['f1']:<6.3f}  {ml['n_pos']}")


if __name__ == "__main__":
    main()
