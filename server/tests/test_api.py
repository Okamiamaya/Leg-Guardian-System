"""HTTP API 與裝置中樞（以模擬 UDP 封包驅動）。"""
import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

import numpy as np

from lg import protocol as P, synthetic as S, motion
from lg.api import Service, serve
from lg.hub import Recorder


class Client:
    """模擬瀏覽器：保存登入 cookie。"""
    def __init__(self, port):
        import http.cookiejar
        self.port = port
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def __call__(self, path, body=None, ctype="application/json"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": ctype})
        try:
            with self.op.open(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def login(self, user, pw, portal):
        return self("/api/auth/login", {"username": user, "password": pw, "portal": portal})


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.svc = Service(db_path=Path(tempfile.mkdtemp()) / "a.sqlite3")
        cls.httpd = serve(cls.svc, "127.0.0.1", 0)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.pw = {"admin": cls.svc.first_login["password"]}

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def login(self, user, portal="therapist"):
        """登入；若被要求改密碼就改成 <帳號>Pass1。"""
        c = Client(self.port)
        code, r = c.login(user, self.pw[user], portal)
        self.assertEqual(code, 200, r)
        if r["me"]["must_change"]:
            new = f"{user}Pass1"
            self.assertEqual(c("/api/auth/password", {"old": self.pw[user], "new": new})[0], 200)
            self.pw[user] = new
        return c

    def admin(self):
        return self.login("admin")

    def make_therapist(self, adm, user, org_id):
        self.pw[user] = "Init12345"
        code, r = adm("/api/accounts", {"role": "therapist", "username": user, "password": "Init12345", "org_id": org_id})
        self.assertEqual(code, 200, r)
        return r["id"]

    def test_org_isolation(self):
        adm = self.admin()
        _, a = adm("/api/orgs", {"name": "甲診所"})
        _, b = adm("/api/orgs", {"name": "乙長照"})
        ta1 = self.make_therapist(adm, "ta1", a["id"])
        ta2 = self.make_therapist(adm, "ta2", a["id"])
        self.make_therapist(adm, "tb1", b["id"])
        tb_id = [x for x in adm("/api/accounts")[1] if x["username"] == "tb1"][0]["id"]
        _, p1 = adm("/api/users", {"name": "甲一", "org_id": a["id"], "therapist_ids": [ta1]})
        _, p2 = adm("/api/users", {"name": "甲二", "org_id": a["id"]})
        _, p3 = adm("/api/users", {"name": "乙一", "org_id": b["id"], "therapist_ids": [tb_id]})
        self.assertEqual(adm("/api/users", {"name": "無機構"})[0], 400)          # 管理者要指定機構

        t = self.login("ta1")
        self.assertEqual([u["id"] for u in t("/api/users")[1]], [p1["id"]])     # 只看到自己診治的
        self.assertEqual(t(f"/api/users/{p2['id']}/summary")[0], 403)          # 同機構但沒診治
        self.assertEqual(t(f"/api/users/{p3['id']}/summary")[0], 403)          # 別的機構
        accts = {x["username"] for x in t("/api/accounts")[1]}
        self.assertEqual(accts, {"ta1", "ta2"})                                # 只看同機構治療師
        self.assertEqual(t("/api/audit")[0], 403)                              # 存取紀錄限管理者
        self.assertEqual([o["id"] for o in t("/api/orgs")[1]], [a["id"]])
        self.assertEqual(t("/api/accounts", {"role": "therapist", "username": "x1", "password": "Abc12345", "org_id": a["id"]})[0], 403)
        self.assertEqual(t(f"/api/users/{p1['id']}/team", {"account_id": tb_id})[0], 400)   # 不能拉別機構
        self.assertEqual(t(f"/api/users/{p1['id']}/team", {"account_id": ta2})[0], 200)
        self.assertEqual([u["id"] for u in self.login("ta2")("/api/users")[1]], [p1["id"]])
        _, p4 = t("/api/users", {"name": "甲四"})                               # 治療師新增 → 自動診治、同機構
        self.assertEqual(self.svc.store.user(p4["id"])["org_id"], a["id"])
        self.assertIn(p4["id"], {u["id"] for u in t("/api/users")[1]})
        self.assertEqual(t(f"/api/users/{p4['id']}/team", {"account_id": ta1, "action": "remove"})[0], 400)  # 最後一位
        self.assertEqual(t("/api/storage/stats")[0], 403)
        self.assertEqual(t("/api/model/retrain", {})[0], 403)
        _, r = adm("/api/demo/simulate", {"user_id": p3["id"]})
        self.assertEqual(t(f"/api/sessions/{r['session_id']}")[0], 403)        # 別人個案的量測
        self.assertEqual([u["id"] for u in self.login("tb1")("/api/users")[1]], [p3["id"]])
        self.assertGreaterEqual(len(adm("/api/users")[1]), 4)                  # 管理者看全部
        self.assertEqual(adm("/api/audit")[0], 200)

    def test_patient_access(self):
        adm = self.admin()
        org = adm("/api/orgs")[1][0]["id"] if adm("/api/orgs")[1] else adm("/api/orgs", {"name": "丙"})[1]["id"]
        _, a = adm("/api/users", {"name": "甲", "org_id": org, "account": {"username": "amy", "password": "amy123"}})
        _, b = adm("/api/users", {"name": "乙", "org_id": org, "account": {"username": "bob", "password": "bob123"}})
        anon = Client(self.port)
        self.assertEqual(anon("/api/users")[0], 401)
        p = Client(self.port)
        self.assertEqual(p.login("amy", "amy123", "therapist")[0], 403)      # 走錯登入口
        self.assertEqual(p.login("amy", "wrong", "patient")[0], 401)
        self.assertEqual(p.login("amy", "amy123", "patient")[0], 200)
        self.assertEqual(p(f"/api/users/{a['id']}/summary")[0], 200)
        self.assertEqual(p(f"/api/users/{b['id']}/summary")[0], 403)
        self.assertEqual(p("/api/users")[0], 403)
        self.assertEqual(p("/api/demo/simulate", {"user_id": a["id"]})[0], 403)  # 患者帳號不能用模擬資料
        self.assertEqual(p("/api/sessions/start", {"device_id": "X", "user_id": b["id"]})[0], 404)  # 只能幫自己量（找不到裝置）
        self.assertEqual(p("/api/auth/logout", {})[0], 200)
        self.assertEqual(p(f"/api/users/{a['id']}/summary")[0], 401)
        self.assertEqual(adm("/api/users", {"name": "x"}, ctype="text/plain")[0], 415)
        actions = [x["action"] for x in adm("/api/audit")[1]]
        self.assertIn("login", actions)
        self.assertIn("login_fail", actions)

    def test_lockout(self):
        adm = self.admin()
        org = adm("/api/orgs", {"name": "鎖定測試"})[1]["id"]
        adm("/api/users", {"name": "丙", "org_id": org, "account": {"username": "carl", "password": "carl123"}})
        c = Client(self.port)
        for _ in range(5):
            c.login("carl", "nope", "patient")
        self.assertEqual(c.login("carl", "carl123", "patient")[0], 429)

    def test_flow(self):
        adm = self.admin()
        org = adm("/api/orgs", {"name": "流程測試"})[1]["id"]
        code, u = adm("/api/users", {"name": "測試", "org_id": org})
        self.assertEqual(code, 200)
        code, r = adm("/api/demo/simulate", {"user_id": u["id"], "problems": ["JERKY"]})
        self.assertEqual(code, 200)
        code, s = adm(f"/api/sessions/{r['session_id']}")
        self.assertIn("JERKY", [f["code"] for f in s["result"]["findings"]])
        self.assertEqual(adm(f"/api/sessions/{r['session_id']}/label", {"labels": ["JERKY"]})[0], 200)
        code, tr = adm(f"/api/users/{u['id']}/trend?metric=sts5_time")
        self.assertEqual(len(tr["points"]), 1)

    def test_migrate_old_database(self):
        """v1.1 的資料庫（沒有機構欄位）升級後：admin 成為管理者、既有治療師保有原本看得到的長者。"""
        import sqlite3
        from lg.auth import hash_password
        d = Path(tempfile.mkdtemp()) / "old.sqlite3"
        c = sqlite3.connect(d)
        c.executescript("""
          CREATE TABLE users(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, birth_year INTEGER, sex TEXT,
            placement TEXT NOT NULL DEFAULT 'single_leg', family_contact TEXT, notes TEXT, created_at REAL NOT NULL);
          CREATE TABLE accounts(id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            pw_hash TEXT NOT NULL, salt TEXT NOT NULL, role TEXT NOT NULL, user_id INTEGER, display_name TEXT,
            must_change INTEGER DEFAULT 0, active INTEGER DEFAULT 1, failed INTEGER DEFAULT 0, locked_until REAL DEFAULT 0,
            created_at REAL, last_login REAL);""")
        c.execute("INSERT INTO users(name,created_at) VALUES('舊長者',0)")
        h, salt = hash_password("Old12345")
        for un, role, uid in [("admin", "therapist", None), ("oldpt", "therapist", None), ("oldp", "patient", 1)]:
            c.execute("INSERT INTO accounts(username,pw_hash,salt,role,user_id,display_name,created_at) VALUES(?,?,?,?,?,?,0)",
                      (un, h, salt, role, uid, un))
        c.commit(); c.close()
        svc = Service(db_path=d)
        self.assertIsNone(svc.first_login)                                     # 已有 admin，不再新建
        acc = {a["username"]: a for a in svc.auth.list()}
        self.assertTrue(acc["admin"]["is_admin"])
        self.assertIsNotNone(acc["oldpt"]["org_id"])
        self.assertEqual(svc.store.patients_of(acc["oldpt"]["id"]), {1})
        self.assertEqual(acc["oldp"]["org_id"], svc.store.user(1)["org_id"])

    def test_recorder_with_packet_loss(self):
        """封包亂序＋5% 掉包，Recorder 仍能組回正確長度並標記缺口。"""
        rec, _ = S.generate(S.Person(), S.SessionSpec(), np.random.default_rng(0))
        ang, rate = motion.tilt_from_imu(rec.acc_g, rec.gyr_dps, 100)
        r = Recorder(1, "X")
        pk = []
        for k in range(len(rec.emg_uv) // 50):
            t = k * 50_000
            pk.append(P.encode_emg(1, len(pk), t, 1000, rec.emg_uv[k * 50:(k + 1) * 50]))
            i = k * 5
            if i + 5 <= len(ang):
                pk.append(P.encode_imu(1, len(pk), t, 100, rec.acc_g[i:i + 5], rec.gyr_dps[i:i + 5], ang[i:i + 5], rate[i:i + 5]))
        rng = np.random.default_rng(1)
        rng.shuffle(pk)
        for b in pk[: int(len(pk) * 0.95)]:
            r.add(P.decode(b))
        out, raw = r.to_recording({})
        self.assertGreater(out.lost_frac, 0.0)
        self.assertLess(out.lost_frac, 0.12)
        self.assertTrue(out.gap_mask.any())

    def test_monitor_recording_saved(self):
        """長者帳號的訊號偵測（mode=monitor）：沒有起立動作的短片段也能分析並存到該長者。"""
        uid = self.svc.store.add_user("監測測試")
        rec, _ = S.generate(S.Person(), S.SessionSpec(), np.random.default_rng(0))
        ang, rate = motion.tilt_from_imu(rec.acc_g, rec.gyr_dps, 100)
        r = Recorder(uid, "X", "monitor")
        for k in range(5000 // 50):   # 只取前 5 秒（還沒開始起立）
            t, i = k * 50_000, k * 5
            r.add(P.decode(P.encode_emg(1, 2 * k, t, 1000, rec.emg_uv[k * 50:(k + 1) * 50])))
            r.add(P.decode(P.encode_imu(1, 2 * k + 1, t, 100, rec.acc_g[i:i + 5], rec.gyr_dps[i:i + 5], ang[i:i + 5], rate[i:i + 5])))
        out, raw = r.to_recording({})
        sid = self.svc.process(self.svc.store.user(uid), out, raw, r.started_at, "X", r.mode)
        s = self.svc.store.session(sid)
        self.assertEqual((s["user_id"], s["mode"]), (uid, "monitor"))


if __name__ == "__main__":
    unittest.main()
