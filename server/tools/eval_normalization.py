"""評估：以次大參考收縮（坐姿伸膝維持數秒）取代 MVC，作為肌電振幅的正規化分母。【模擬】

問題：每次重新穿戴，電極位置與皮膚接觸都會讓 µV 整體放大或縮小（增益變動）。除以同一天的參考收縮可以
抵銷它，但參考收縮每天也做得不完全一樣，會加入新的誤差。何者較好取決於兩種誤差誰大。

做法：起立坐下與參考收縮的訊號都由合成產生器產生，經過正式的濾波、分段與特徵擷取；再套上日間變動，
以正式規則（低於個人基準 × quad_rel_low 判為出力不足）計算誤報率與偵測率。
變動大小參考文獻，但多為其他肌肉或動作的實驗室數據；結果只能比較方法，不能代表真人表現。

用法：  python tools/eval_normalization.py            （約 20 秒）
        python tools/eval_normalization.py --people 120 --json out.json
"""
import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lg import dsp  # noqa: E402
from lg import synthetic as S  # noqa: E402
from lg.config import SETTINGS  # noqa: E402
from lg.features import extract  # noqa: E402

BASE_DAYS, TEST_DAYS = 10, 4        # 錨點基準至少 10 個有效天
WITHIN_CV = 0.09                    # 同一天內重複收縮 8–10%（Yang & Winter 1983，肱三頭肌）
EFFORT_CV = 0.09                    # 起立動作本身的日間變動【假設：與同日重複相同】
HOLD_LEVEL, HOLD_S = 0.25, 5.0      # 參考收縮強度（相對起立峰值）【假設】與秒數
GAIN_CVS = (0.0, 0.05, 0.10, 0.15, 0.20, 0.30, 0.40)
REF_CVS = (0.05, 0.10, 0.15, 0.35)  # 參考收縮的日間變動；0.35 ≈ 抗重力伸膝、股直肌的 %SEM（Moissenet 2022）
METHODS = ("raw", "ref1", "ref3")
NAMES = {"raw": "現行：除以個人基準", "ref1": "參考收縮 1 次", "ref3": "參考收縮 3 次平均"}


def sts_rms(person: S.Person, rng, gain: float = 1.0) -> float:
    rec, _ = S.generate(person, S.SessionSpec(), rng)
    rec.emg_uv = rec.emg_uv * gain
    return extract(rec, SETTINGS["placements"]["single_leg"])["features"]["ag_rms"]


def hold_rms(person: S.Person, rng, fs: int = 1000) -> float:
    """坐姿伸膝維持：固定強度的股外側肌訊號，取中段 RMS（與起立訊號同樣的濾波）。"""
    n = int((HOLD_S + 2) * fs)
    x = person.vl_amp * HOLD_LEVEL * S._carrier(n, fs, person.mdf_scale, rng) + rng.normal(0, person.noise_uv, n)
    y = dsp.clean_emg(x[:, None], fs)[:, 0]
    return dsp.rms(y[fs:-fs])


def one_person(seed: int):
    rng = np.random.default_rng(seed)
    p = S.Person.random(rng)
    days = BASE_DAYS + TEST_DAYS
    return [sts_rms(p, rng) for _ in range(days)], [[hold_rms(p, rng) for _ in range(3)] for _ in range(days)]


def signals(people: int, workers: int = 4):
    with ProcessPoolExecutor(workers) as ex:
        r = list(ex.map(one_person, range(5000, 5000 + people), chunksize=4))
    return np.array([a for a, _ in r]), np.array([b for _, b in r])     # (人, 天)、(人, 天, 3 次)


def simulate(sts, hold, gain_cv: float, ref_cv: float, keep: float = 1.0, reps: int = 200, seed: int = 1) -> dict:
    """回傳各方法的 rel＝測試日指標 ÷ 基準期中位數。keep：測試日前側出力剩下的比例（1＝沒有變化）。"""
    rng = np.random.default_rng(seed)
    ln = lambda cv, shape: np.exp(rng.normal(0, np.sqrt(np.log1p(cv ** 2)), shape))
    shape = (reps, *sts.shape)
    gain = ln(gain_cv, shape)
    x = sts * ln(EFFORT_CV, shape) * gain
    x[..., BASE_DAYS:] *= keep
    h = hold * ln(WITHIN_CV, (*shape, 3)) * (ln(ref_cv, shape) * gain)[..., None]
    out = {}
    for name, v in (("raw", x), ("ref1", x / h[..., 0]), ("ref3", x / h.mean(-1))):
        out[name] = v[..., BASE_DAYS:] / np.median(v[..., :BASE_DAYS], -1, keepdims=True)
    return out


def table(sts, hold) -> list[dict]:
    thr = SETTINGS["rules"]["quad_rel_low"]
    rows = []
    for ref_cv in REF_CVS:
        for gain_cv in GAIN_CVS:
            ok, weak = simulate(sts, hold, gain_cv, ref_cv), simulate(sts, hold, gain_cv, ref_cv, keep=0.6)
            rows.append({"ref_cv": ref_cv, "gain_cv": gain_cv, **{
                m: {"cv": float(np.std(np.log(ok[m]))), "false_alarm": float(np.mean(ok[m] <= thr)),
                    "detect": float(np.mean(weak[m] <= thr))} for m in METHODS}})
    return rows


def crossover(sts, hold, ref_cv: float) -> float | None:
    """參考收縮（3 次平均）開始比現行方法穩定的增益變動；掃描到 60% 仍沒有就回傳 None。"""
    for g in np.arange(0, 0.601, 0.01):
        r = simulate(sts, hold, float(g), ref_cv, reps=60)
        if np.std(np.log(r["ref3"])) < np.std(np.log(r["raw"])):
            return round(float(g), 2)
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--people", type=int, default=60)
    ap.add_argument("--json", default=None)
    a = ap.parse_args()
    sts, hold = signals(a.people)
    # 檢查「增益與出力可以事後相乘」：直接把縮小的訊號送進正式管線，與相乘的結果比較
    p = S.Person()
    full, scaled = sts_rms(p, np.random.default_rng(3)), sts_rms(p, np.random.default_rng(3), 0.6)
    less = sts_rms(replace(p, vl_amp=p.vl_amp * 0.6, bf_ratio=p.bf_ratio / 0.6), np.random.default_rng(3))
    print(f"線性檢查（應為 0.60）：增益 ×0.6 → {scaled / full:.3f}；出力 ×0.6 → {less / full:.3f}\n")

    rows = table(sts, hold)
    print("誤報＝沒有變化卻低於門檻；偵測＝前側出力剩 60% 時低於門檻（門檻 = 個人基準 ×"
          f" {SETTINGS['rules']['quad_rel_low']}）\n")
    for ref_cv in REF_CVS:
        print(f"參考收縮日間變動 {ref_cv:.0%}")
        print("  增益變動 | " + " | ".join(f"{NAMES[m]}（CV 誤報 偵測）" for m in METHODS))
        for r in rows:
            if r["ref_cv"] == ref_cv:
                print(f"  {r['gain_cv']:>7.0%}  | " + " | ".join(
                    f"{r[m]['cv']:>6.1%} {r[m]['false_alarm']:>6.1%} {r[m]['detect']:>6.1%}" for m in METHODS))
        c = crossover(sts, hold, ref_cv)
        print(f"  → 增益變動超過 {c:.0%} 時，參考收縮（3 次平均）才比較穩定\n" if c is not None else
              "  → 增益變動到 60% 為止，參考收縮都沒有比較穩定\n")
    if a.json:
        Path(a.json).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
