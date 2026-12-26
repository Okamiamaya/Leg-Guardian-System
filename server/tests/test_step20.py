"""步驟 20：基準期灰燈、振幅類建立中、時序初步、初評狀態、個人參數範圍與紀錄、校準版本提示、戰情室。"""
import copy
import tempfile
import threading
import time
import unittest
from pathlib import Path

from lg.api import Service, serve
from lg.config import SETTINGS, calibration_warnings
from tests.test_api import Client

DAY = 86400.0


class Step20(unittest.TestCase):
    def setUp(self):
        self.svc = Service(db_path=Path(tempfile.mkdtemp()) / "t.sqlite3")
        self.uid = self.svc.store.add_user("測試", 1945, "F")
        self.t0 = time.time() - 60 * DAY

    def sim(self, day, problems=(), sev=0.8):
        sid = self.svc.simulate(self.uid, problems, sev, t=self.t0 + day * DAY, seed=day, keep_raw=False)
        return self.svc.store.session(sid)["result"]

    def test_building_gray_and_amplitude_withheld(self):           # A4、B3
        r = self.sim(0, ["QUAD_UNDERUSE"])
        self.assertEqual(r["level"], "building")
        self.assertFalse(r["amp_ready"])
        self.assertNotIn("QUAD_UNDERUSE", [f["code"] for f in r["scores"]])

    def test_timing_rule_preliminary_from_day_one(self):            # B2
        r = self.sim(0, ["LATE_QUAD_ONSET"], 0.9)
        f = [x for x in r["scores"] if x["code"] == "LATE_QUAD_ONSET"]
        self.assertTrue(f and f[0]["preliminary"])

    def test_ready_after_window_and_initial_assessment(self):       # A4、B1、C2
        for d in range(40):
            if d == 7:
                self.svc.store.add_assessment(self.uid, "initial", "normal", "t", t=self.t0 + 7 * DAY + 3600)
            r = self.sim(d)
        st = self.svc.store.baseline_status(self.uid)
        self.assertTrue(st["ready"] and st["valid_days"] >= 10)
        self.assertIsNotNone(st["reject_rate"])
        self.assertTrue(r["amp_ready"])
        self.assertIn(r["status"]["key"], ("maintain", "worse"))
        self.assertIn("ag_rms", self.svc.store.anchor(self.uid))

    def test_review_schedule_weeks(self):                           # E1
        for d in (0, 30, 59):
            self.sim(d)
        rv = self.svc.review_info(self.uid)
        self.assertEqual([x["week"] for x in rv["schedule"]], [5, 9])
        self.assertTrue(rv["due"])

    def test_reset_restarts_baseline_period(self):                  # E5
        for d in range(40):
            self.sim(d)
        self.assertTrue(self.svc.store.baseline_status(self.uid)["ready"])
        self.svc.store.reset_baseline(self.uid)
        self.assertEqual(self.svc.store.baseline_status(self.uid)["phase"], "building")

    def test_calibration_warning_on_version_change(self):           # A3
        cfg = copy.deepcopy(SETTINGS)
        self.assertEqual(calibration_warnings(cfg), [])
        cfg["calibration"]["gate_version"] += 1
        self.assertTrue(calibration_warnings(cfg))


class Step20Api(unittest.TestCase):
    """透過 HTTP：個人參數範圍、系統層不能改、原因必填、紀錄完整、戰情室。"""

    @classmethod
    def setUpClass(cls):
        cls.svc = Service(db_path=Path(tempfile.mkdtemp()) / "a.sqlite3")
        cls.httpd = serve(cls.svc, "127.0.0.1", 0)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        c = Client(cls.httpd.server_address[1])
        pw = cls.svc.first_login["password"]
        c.login("admin", pw, "therapist")
        c("/api/auth/password", {"old": pw, "new": "adminPass1"})
        cls.c = c
        oid = cls.svc.store.default_org_id()
        cls.uid = c("/api/users", {"name": "甲", "org_id": oid})[1]["id"]
        cls.svc.simulate(cls.uid, t=time.time() - DAY, seed=1, keep_raw=False)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_params_range_reason_and_log(self):
        u = f"/api/users/{self.uid}/params"
        self.assertEqual(self.c(u, {"params": {"z_threshold": 2.5}})[0], 400)                     # 沒原因
        self.assertEqual(self.c(u, {"params": {"z_threshold": 3.5}, "reason": "x"})[0], 400)       # 超出範圍
        self.assertEqual(self.c(u, {"params": {"onset_tkeo_h": 8}, "reason": "x"})[0], 403)        # 系統層
        self.assertEqual(self.c(u, {"params": {"z_threshold": 2.5}, "reason": "誤報多"})[0], 200)
        d = self.c(f"/api/users/{self.uid}/assessments")[1]
        self.assertEqual(d["params"]["z_threshold"], 2.5)
        ch = [x for x in d["changes"] if x["param"] == "z_threshold"][0]
        self.assertEqual((ch["old_value"], ch["new_value"], ch["reason"]), (2.0, 2.5, "誤報多"))
        self.assertIn("param_change", [a["action"] for a in self.c("/api/audit")[1]])
        t = self.c(f"/api/users/{self.uid}/trend?metric=sts5_time")[1]
        self.assertTrue(t["marks"])

    def test_assessment_and_reset_reason(self):
        self.assertEqual(self.c(f"/api/users/{self.uid}/assessments", {"label": "X"})[0], 400)
        code, r = self.c(f"/api/users/{self.uid}/assessments", {"label": "E1", "sts5_stopwatch_s": 12.3, "grip_kg": 18})
        self.assertEqual(code, 200, r)
        self.assertEqual(self.c(f"/api/users/{self.uid}/reset_baseline", {})[0], 400)
        self.assertEqual(self.c(f"/api/users/{self.uid}/reset_baseline", {"reason": "換電極位置"})[0], 200)

    def test_warroom(self):
        code, w = self.c("/api/warroom")
        self.assertEqual(code, 200)
        self.assertEqual(w["kpi"]["total"], len(w["tiles"]))
        self.assertTrue(any(t["id"] == self.uid for t in w["tiles"]))


if __name__ == "__main__":
    unittest.main()
