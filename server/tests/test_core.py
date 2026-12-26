"""伺服器核心：協定、訊號處理、資料庫、AI 管線。"""
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

from lg import dsp, protocol as P, synthetic as S
from lg.analysis.engine import Analyzer
from lg.storage import codec
from lg.storage.weighted import DecayStats
from lg.storage.retention import compact


class Protocol(unittest.TestCase):
    def test_roundtrip(self):
        uv = np.arange(100).reshape(50, 2) - 50
        p = P.decode(P.encode_emg(0xABCD, 7, 1000, 1000, uv, sat=2))
        self.assertEqual((p.type, p.seq, p.t_us, p.body["sat"]), (P.PT_EMG, 7, 1000, 2))
        np.testing.assert_array_equal(p.body["uv"], uv)

    def test_crc_rejects_corruption(self):
        b = bytearray(P.encode_status(1, 1, 1))
        b[10] ^= 0xFF
        with self.assertRaises(P.PacketError):
            P.decode(bytes(b))


class Dsp(unittest.TestCase):
    def test_mdf_of_band_noise(self):
        rng = np.random.default_rng(0)
        x = dsp.bandpass(rng.normal(size=4000), 1000, 60, 140)
        mdf, mnf = dsp.spectrum_freqs(x, 1000)
        self.assertTrue(80 < mdf < 120, mdf)

    def test_onset(self):
        env = np.r_[np.full(500, 2.0), np.full(500, 50.0)] + np.random.default_rng(0).normal(0, .3, 1000)
        self.assertTrue(495 <= dsp.onset_index(env, 1000, slice(0, 400)) <= 510)

    def test_tkeo(self):
        x = np.array([1.0, 2.0, 3.0, 2.0, 1.0])
        self.assertEqual(dsp.tkeo(x)[1:-1].tolist(), [4 - 3, 9 - 4, 4 - 3])
        rng = np.random.default_rng(0)
        emg = dsp.bandpass(np.r_[rng.normal(0, 5, 1000), rng.normal(0, 100, 1000)], 1000)
        on = dsp.onset_index(dsp.envelope_tkeo(emg, 1000), 1000, slice(0, 800), 15.0)
        self.assertTrue(on is not None and 980 <= on <= 1030, on)

    def test_tkeo_walk_back_on_slow_ramp(self):
        """緩慢出力時，單用高門檻會明顯偏晚；往回找靜息平均應大幅改善，且不比線性法晚。"""
        n0, ramp = 1500, 600
        late, fixed, linear = [], [], []
        for seed in range(20):
            rng = np.random.default_rng(seed)
            amp = np.r_[np.zeros(n0), 0.5 - 0.5 * np.cos(np.pi * np.arange(ramp) / ramp), np.ones(400)]
            emg = dsp.bandpass(rng.normal(0, 4, amp.size) + 200 * amp * rng.normal(0, 1, amp.size), 1000)
            env, rest = dsp.envelope_tkeo(emg, 1000), slice(0, 1200)
            late.append(dsp.onset_index(env, 1000, rest, 15.0, 25, 500) - n0)
            fixed.append(dsp.onset_index(env, 1000, rest, 15.0, 25, 500, walk_back=True) - n0)
            linear.append(dsp.onset_index(dsp.envelope_lp(emg, 1000), 1000, rest, 3.0, 25, 500) - n0)
        self.assertLess(np.median(fixed), 0.6 * np.median(late))
        self.assertLess(np.median(fixed), np.median(linear) + 10)
        self.assertGreater(min(fixed), -50)      # 不會往回退過頭

    def test_cci_bounds(self):
        a = np.ones(100)
        self.assertAlmostEqual(dsp.cci(a, a), 1.0)
        self.assertAlmostEqual(dsp.cci(a, 0 * a), 0.0)

    def test_spike_detection(self):
        rng = np.random.default_rng(0)
        x = rng.normal(0, 80, 1500)
        self.assertEqual(dsp.spike_fraction(x, 1000), 0.0)
        x[700:703] += 3000
        self.assertGreater(dsp.spike_fraction(x, 1000), 0)


class Storage(unittest.TestCase):
    def test_codec_lossless(self):
        a = (np.random.default_rng(0).normal(0, 300, (3000, 2))).astype(np.int16)
        np.testing.assert_array_equal(codec.decode(codec.encode(a), a.shape), a)

    def test_decay_stats_matches_bruteforce(self):
        rng = np.random.default_rng(1)
        ts = np.sort(rng.uniform(0, 100, 40)) * 86400
        xs = rng.normal(10, 1, 40)
        st = DecayStats()
        for t, x in zip(ts, xs):
            st.n = min(st.n, 4)             # 關掉截尾以便和公式比較
            st.update(x, t, 28)
        w = 0.5 ** ((ts[-1] - ts) / 86400 / 28)
        mean = (w * xs).sum() / w.sum()
        var = (w * (xs - mean) ** 2).sum() / w.sum()
        self.assertAlmostEqual(st.mean, mean, places=9)
        self.assertAlmostEqual(st.var, var, places=9)

    def test_newer_data_weighs_more(self):
        st = DecayStats()
        for d in range(60):
            st.update(10.0 if d < 30 else 12.0, d * 86400, 14)
        self.assertGreater(st.mean, 11.5)   # 最近 30 天為 12 → 基準應靠近 12

    def test_retention_tiers(self):
        d = Path(tempfile.mkdtemp())
        from lg.api import Service
        svc = Service(db_path=d / "t.sqlite3")
        uid = svc.store.add_user("t")
        now = time.time()
        very_old = svc.simulate(uid, t=now - 200 * 86400, seed=0)
        old = svc.simulate(uid, t=now - 60 * 86400, seed=1)
        new = svc.simulate(uid, t=now - 1 * 86400, seed=2)
        r = compact(svc.store, svc.cfg, now)
        self.assertEqual(svc.store.session(new)["raw_tier"], 0)        # 近期：完整
        self.assertEqual(svc.store.session(old)["raw_tier"], 1)        # 60 天：包絡線
        self.assertEqual(svc.store.session(very_old)["raw_tier"], 2)   # 200 天：只留特徵
        self.assertIn("env", svc.store.get_raw(old))
        self.assertGreaterEqual(r["to_features"], 1)


class Pipeline(unittest.TestCase):
    """每種注入的發力問題，規則＋AI 都應判讀出來（合成資料）。"""

    @classmethod
    def setUpClass(cls):
        cls.an = Analyzer(store=None)

    def analyze(self, problems, seed):
        rng = np.random.default_rng(seed)
        person = S.Person.random(rng)
        rec, _ = S.generate(person, S.SessionSpec(problems=set(problems), severity=0.8), rng)
        return self.an.analyze(rec, {"id": None, "placement": "single_leg"})

    def test_each_problem_detected(self):
        for code in S.PROBLEMS:
            if code == "QUAD_UNDERUSE":
                continue        # 需要個人基準，另測
            hits = sum(code in [f["code"] for f in self.analyze([code], s)["findings"]] for s in range(4))
            self.assertGreaterEqual(hits, 3, code)

    def test_healthy_mostly_green(self):
        lv = [self.analyze([], s)["level"] for s in range(6)]
        self.assertGreaterEqual(lv.count("green"), 5, lv)

    def test_noisy_signal_flags_quality(self):
        rng = np.random.default_rng(2)
        rec, _ = S.generate(S.Person(), S.SessionSpec(mains_uv=80), rng)
        r = self.an.analyze(rec, {"id": None, "placement": "single_leg"})
        self.assertEqual(r["findings"][0]["code"], "SIGNAL_QUALITY")


class Normalization(unittest.TestCase):
    """次大參考收縮的評估工具：增益變動要能抵銷；參考收縮不穩時反而變差。"""

    def test_reference_helps_only_when_gain_varies_more(self):
        from tools import eval_normalization as E
        sts, hold = np.full((20, E.BASE_DAYS + E.TEST_DAYS), 100.0), np.full((20, E.BASE_DAYS + E.TEST_DAYS, 3), 30.0)
        cv = lambda gain, ref: {m: float(np.std(np.log(v))) for m, v in E.simulate(sts, hold, gain, ref).items()}
        self.assertAlmostEqual(cv(0.4, 0.1)["ref3"], cv(0.0, 0.1)["ref3"], places=6)
        self.assertLess(cv(0.3, 0.1)["ref3"], cv(0.3, 0.1)["raw"])
        self.assertGreater(cv(0.05, 0.15)["ref3"], cv(0.05, 0.15)["raw"])
        self.assertLess(cv(0.0, 0.05)["ref3"], cv(0.0, 0.05)["ref1"])


if __name__ == "__main__":
    unittest.main()
