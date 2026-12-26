"""韌體 C++ 純運算模組 vs Python 版逐點比對（需要 g++；沒有就跳過）。"""
import hmac
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from lg import devauth, motion, protocol as P, synthetic as S

FW = Path(__file__).resolve().parents[2] / "firmware"
SRC = FW / "host_test" / "test_dsp.cpp"


@unittest.skipUnless(shutil.which("g++"), "需要 g++")
class FirmwareCrossCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.exe = cls.tmp / "test_dsp"
        subprocess.run(["g++", "-std=c++17", "-O2", "-o", str(cls.exe), str(SRC)], check=True)
        rec, cls.truth = S.generate(S.Person(), S.SessionSpec(random_mount=True), np.random.default_rng(3))
        cls.rec = rec
        cls.imu_csv = cls.tmp / "imu.csv"
        np.savetxt(cls.imu_csv, np.hstack([rec.acc_g, rec.gyr_dps]), delimiter=",", fmt="%.6f")

    def run_fw(self, mode, csv):
        out = self.tmp / f"{mode}.out"
        r = subprocess.run([str(self.exe), mode, str(csv), str(out)], capture_output=True, text=True, check=True)
        return out, r.stderr

    def test_biquad_matches_python(self):
        x = np.random.default_rng(0).normal(0, 100, 3000)
        csv = self.tmp / "x.csv"
        np.savetxt(csv, x, fmt="%.6f")
        out, _ = self.run_fw("biquad", csv)
        c = np.loadtxt(out, delimiter=",")
        for col, f in enumerate([motion.Biquad.lowpass(1000, 6), motion.Biquad.highpass(1000, 20),
                                 motion.Biquad.notch(1000, 60, 8)]):
            py = np.array([f.process(v) for v in x])
            err = np.max(np.abs(py - c[:, col])) / (np.max(np.abs(py)) + 1e-9)
            self.assertLess(err, 1e-3, f"col {col}")

    def test_emg_chain_rejects_mains_and_dc(self):
        t = np.arange(4000) / 1000
        mv = 1650 + 2.0 * np.sin(2 * np.pi * 60 * t) + np.random.default_rng(1).normal(0, 0.8, t.size)
        csv = self.tmp / "mv.csv"
        np.savetxt(csv, mv, fmt="%.5f")
        out, err = self.run_fw("emgchain", csv)
        uv = np.loadtxt(out)[2000:]
        # 60 Hz 2 mV（= 10 µV 皮膚端）應被陷波大幅衰減，只剩雜訊（0.8 mV/200 = 4 µV）
        self.assertLess(np.sqrt(np.mean(uv ** 2)), 6.0)
        self.assertIn("mid=1650", err)

    def test_tilt_matches_python(self):
        out, _ = self.run_fw("tilt", self.imu_csv)
        c = np.loadtxt(out, delimiter=",")
        py = motion.up_vectors(self.rec.acc_g, self.rec.gyr_dps, self.rec.fs_imu)
        ang = np.degrees(np.arccos(np.clip(np.sum(c[:, :3] * py, 1), -1, 1)))
        self.assertLess(ang.max(), 0.2)    # 兩邊重力向量差 < 0.2°

    def test_sts_counts_five(self):
        out, _ = self.run_fw("sts", self.imu_csv)
        txt = out.read_text()
        self.assertIn("TOTAL stands=5", txt)

    def test_packet_decodes_in_python(self):
        out, err = self.run_fw("packet", self.imu_csv)
        b = out.read_bytes()
        n1 = int.from_bytes(b[:2], "little")
        p1 = P.decode(b[2:2 + n1])
        self.assertEqual(p1.type, P.PT_EMG)
        self.assertEqual(p1.seq, 42)
        self.assertEqual(p1.body["uv"].tolist(), [[1, -2], [300, -400], [32767, -32768]])
        rest = b[2 + n1:]
        n2 = int.from_bytes(rest[:2], "little")
        p2 = P.decode(rest[2:2 + n2])
        self.assertEqual(p2.body["battery_mv"], 3987)
        self.assertEqual(p2.body["reps"], 4)
        self.assertEqual(p2.body["overruns"], 3)
        self.assertIn("sizeof Status=26 Cal=52 ImuSample=16 Header=20", err)

    def test_hmac_matches_standard_vectors(self):
        """RFC 4231 測試向量，加上各種長度（跨 SHA-256 區塊邊界）與 Python 標準函式庫比對。"""
        vec = [(b"\x0b" * 20, b"Hi There", "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7"),
               (b"Jefe", b"what do ya want for nothing?", "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"),
               (b"\xaa" * 131, b"Test Using Larger Than Block-Size Key - Hash Key First",
                "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54")]
        key = bytes(range(32))
        vec += [(key, bytes(i % 251 for i in range(n)), None) for n in (1, 54, 55, 56, 63, 64, 65, 119, 120, 128, 490)]
        f = self.tmp / "hmac.txt"
        f.write_text("\n".join(f"{k.hex()} {m.hex()}" for k, m, _ in vec) + "\n")
        out, _ = self.run_fw("hmac", f)
        got = out.read_text().split()
        self.assertEqual(len(got), len(vec))
        for (k, m, want), g in zip(vec, got):
            self.assertEqual(g, want or hmac.new(k, m, "sha256").hexdigest(), len(m))

    def test_signed_link_firmware_vs_server(self):
        """真正的韌體程式碼與伺服器互相驗證；竄改、重放、過期的指令韌體都要拒絕。"""
        key, dev, boot = bytes(range(32)), 0xC3D0BEEF, 7 << 32
        cmd = lambda sess, ctr, text, k=key, d=dev, b=boot: devauth.seal_command(k, d, b, sess, ctr, text)
        good = cmd(100, 1, "LGSRV")
        steps = [(None, "status"),
                 ("NO", b"START"), ("NO", b"LGSRV"),                      # 沒有簽章
                 ("NO", cmd(100, 1, "START")),                            # 還沒建立連線就下指令
                 ("NO", cmd(100, 1, "LGSRV", k=bytes(32))),               # 錯誤的金鑰
                 ("NO", cmd(100, 1, "LGSRV", d=dev ^ 1)),                 # 給別台裝置的
                 ("NO", cmd(100, 1, "LGSRV", b=boot - (1 << 32)))]        # 上次開機時錄到的
        steps += [("NO", good[:i] + bytes([good[i] ^ 1]) + good[i + 1:]) for i in range(len(good))]
        steps += [("NO", good[:-1]), ("NO", good + b"x"), ("NO", good * 3),
                  ("OK LGSRV", good), ("NO", good),                       # 同一個封包只能用一次
                  (None, "status"), (None, "emg"),
                  ("OK CAL", cmd(100, 3, "CAL")), ("OK START", cmd(100, 2, "START")), ("NO", cmd(100, 2, "START")),
                  ("NO", cmd(99, 9, "LGSRV")), ("NO", cmd(200, 1, "STOP")), ("OK LGSRV", cmd(200, 1, "LGSRV")),
                  ("NO", cmd(100, 50, "START")),                          # 舊連線的指令
                  ("OK " + "A" * 31, cmd(200, 2, "A" * 31)),
                  ("RESTART", "restart"), ("NO", cmd(200, 3, "START"))]
        f = self.tmp / "auth.txt"
        f.write_text(f"{key.hex()} {dev} 7\n" + "\n".join(s if isinstance(s, str) else s.hex() for _, s in steps) + "\n")
        out, _ = self.run_fw("auth", f)
        lines = out.read_text().splitlines()
        self.assertEqual(len(lines), len(steps))
        for i, ((want, _), got) in enumerate(zip(steps, lines)):
            if want:
                self.assertEqual(got, want, f"步驟 {i}")
        signed = [bytes.fromhex(g) for (_, s), g in zip(steps, lines) if s in ("status", "emg")]
        self.assertEqual([devauth.open_packet(key, b)[1:] for b in signed], [(boot, 0), (boot, 100), (boot, 100)])
        self.assertEqual(devauth.open_packet(key, signed[0])[0].body["reps"], 4)
        self.assertEqual(devauth.open_packet(key, signed[2])[0].body["uv"].shape, (112, 2))
        self.assertEqual(len(signed[2]), 508)                             # 加簽章後仍與舊版實機驗證過的封包一樣大


if __name__ == "__main__":
    unittest.main()
