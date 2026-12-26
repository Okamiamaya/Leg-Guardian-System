"""資安攻擊測試：用攻擊者的手法打本地端伺服器，確認每一種都被擋下。

涵蓋：未登入存取、越權（IDOR）、提權、帳號列舉、暴力破解、CSRF、SQL 注入、路徑穿越、
畸形請求（超大／負數 Content-Length、非物件 JSON）、Slowloris、工作階段管理、安全標頭、裝置控制權限。
"""
import json
import re
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from lg.api import ROUTES, Handler, Service, serve
from lg.hub import Device
from tests.test_api import Client


class Security(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.svc = Service(db_path=Path(tempfile.mkdtemp()) / "s.sqlite3")
        cls.svc.hub.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)   # 給裝置指令一個出口（不接真的硬體）
        cls.old_timeout = Handler.timeout
        Handler.timeout = 3                      # 縮短 Slowloris 測試時間（正式環境見 api.py）
        cls.httpd = serve(cls.svc, "127.0.0.1", 0)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.pw = {"admin": cls.svc.first_login["password"]}
        adm = cls._login("admin", "therapist", first=True)
        cls.org_a = adm("/api/orgs", {"name": "甲"})[1]["id"]
        cls.org_b = adm("/api/orgs", {"name": "乙"})[1]["id"]
        for un, org in (("ther_a", cls.org_a), ("ther_b", cls.org_b)):
            adm("/api/accounts", {"role": "therapist", "username": un, "password": "Init12345", "org_id": org})
            cls.pw[un] = "Init12345"
        ta_id = [a["id"] for a in adm("/api/accounts")[1] if a["username"] == "ther_a"][0]
        cls.ua = adm("/api/users", {"name": "長者A", "org_id": cls.org_a, "therapist_ids": [ta_id],
                                    "account": {"username": "pat_a", "password": "pa1234"}})[1]["id"]
        cls.ub = adm("/api/users", {"name": "長者B", "org_id": cls.org_b,
                                    "account": {"username": "pat_b", "password": "pb1234"}})[1]["id"]
        cls.pw.update(pat_a="pa1234", pat_b="pb1234")
        cls.sid_b = adm("/api/demo/simulate", {"user_id": cls.ub})[1]["session_id"]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        Handler.timeout = cls.old_timeout

    @classmethod
    def _login(cls, user, portal, first=False):
        cls.svc.auth._ip_hits.clear()            # 同一個 IP 登入很多次，避免觸發測試以外的頻率限制
        c = Client(cls.port)
        code, r = c.login(user, cls.pw[user], portal)
        assert code == 200, r
        if r["me"]["must_change"]:
            new = f"{user}Pass1"
            assert c("/api/auth/password", {"old": cls.pw[user], "new": new})[0] == 200
            cls.pw[user] = new
        return c

    def raw(self, data: bytes, wait=5.0) -> bytes:
        """送出原始 HTTP 位元組（瀏覽器不會送的畸形請求）。"""
        with socket.create_connection(("127.0.0.1", self.port), timeout=wait) as s:
            s.sendall(data)
            out = b""
            try:
                while chunk := s.recv(65536):
                    out += chunk
            except TimeoutError:
                pass
        return out

    # ------------------------------------------------------------------ 存取控制
    def test_every_route_requires_login(self):
        """列舉所有 API：除了公開的 3 個，未登入一律 401。"""
        anon = Client(self.port)
        public = []
        for method, rx, name, access in ROUTES:
            path = re.sub(r"\(\\d\+\)|\(\\w\+\)", "1", rx.pattern.strip("^$")).replace("\\.", ".")
            if access == "public":
                public.append(name)
                continue
            code, _ = anon(path, {} if method == "POST" else None)
            self.assertEqual(code, 401, f"{method} {path}")
        self.assertEqual(sorted(public), ["auth_login", "auth_logout", "health"])

    def test_idor_patient(self):
        """長者 A 改網址裡的編號，也看不到長者 B 的資料。"""
        pa = self._login("pat_a", "patient")
        for path in (f"/api/users/{self.ub}/summary", f"/api/users/{self.ub}/sessions",
                     f"/api/users/{self.ub}/trend", f"/api/sessions/{self.sid_b}"):
            self.assertEqual(pa(path)[0], 403, path)
        self.assertEqual(pa(f"/api/users/{self.ua}/summary")[0], 200)

    def test_idor_therapist_cross_org(self):
        """甲機構治療師看不到、改不到乙機構的長者。"""
        ta = self._login("ther_a", "therapist")
        for path, body in ((f"/api/users/{self.ub}/summary", None), (f"/api/sessions/{self.sid_b}", None),
                           (f"/api/users/{self.ub}/export.csv", None), (f"/api/users/{self.ub}/notes", {"text": "x"}),
                           (f"/api/sessions/{self.sid_b}/label", {"labels": []}),
                           (f"/api/users/{self.ub}/reset_baseline", {}), ("/api/demo/simulate", {"user_id": self.ub})):
            self.assertEqual(ta(path, body)[0], 403, path)
        pb_acc = self.svc.auth.for_user(self.ub)["id"]
        self.assertEqual(ta(f"/api/accounts/{pb_acc}/password", {"password": "hacked1"})[0], 403)

    def test_privilege_escalation(self):
        """長者帳號碰不到治療師功能；治療師碰不到管理者功能，也不能自己建管理者。"""
        pa = self._login("pat_a", "patient")
        for path, body in (("/api/users", None), ("/api/accounts", None), ("/api/model", None),
                           ("/api/users", {"name": "x"}), ("/api/accounts", {"role": "patient", "user_id": self.ua}),
                           ("/api/demo/simulate", {"user_id": self.ua})):
            self.assertEqual(pa(path, body)[0], 403, path)
        ta = self._login("ther_a", "therapist")
        for path, body in (("/api/audit", None), ("/api/storage/stats", None), ("/api/orgs", {"name": "x"}),
                           ("/api/model/retrain", {}),
                           ("/api/accounts", {"role": "therapist", "username": "evil", "password": "Evil12345",
                                              "is_admin": True})):
            self.assertEqual(ta(path, body)[0], 403, path)
        adm_id = [a for a in self.svc.auth.list() if a["is_admin"]][0]["id"]
        self.assertEqual(ta(f"/api/accounts/{adm_id}/password", {"password": "Hacked123"})[0], 403)
        self.assertEqual(ta(f"/api/accounts/{adm_id}/active", {"active": False})[0], 403)

    def test_device_control_requires_ownership(self):
        """別人正在量測時，其他長者不能停止、校正或搶用那台裝置。"""
        dev = "AAAA0001"
        self.svc.hub.devices[dev] = Device(dev, ("127.0.0.1", 9))
        self.svc.hub.devices[dev].last_seen = time.time()
        self.svc.hub.start_session(dev, self.ua)
        try:
            pb = self._login("pat_b", "patient")
            self.assertEqual(pb("/api/sessions/stop", {"device_id": dev})[0], 403)
            self.assertEqual(pb(f"/api/devices/{dev}/calibrate", {})[0], 403)
            self.assertTrue(self.svc.hub.devices[dev].recorder and not self.svc.hub.devices[dev].recorder.finished)
            self.assertEqual(self._login("pat_a", "patient")("/api/sessions/stop", {"device_id": dev})[0], 200)
        finally:
            self.svc.hub.devices.pop(dev, None)

    # ------------------------------------------------------------------ 登入攻擊
    def test_no_username_enumeration(self):
        """帳號存在與否，錯誤訊息和狀態碼都一樣（攻擊者無法列出有效帳號）。"""
        self.svc.auth._ip_hits.clear()
        anon = Client(self.port)
        real = anon.login("ther_b", "wrong-password", "therapist")
        fake = anon.login("nobody_here", "wrong-password", "therapist")
        self.assertEqual(real, fake)
        # 停用的帳號：沒有正確密碼時，也不能看出它存在
        self.svc.auth.db.execute("UPDATE accounts SET active=0 WHERE username='pat_b'")
        try:
            off = anon.login("pat_b", "wrong-password", "patient")
            fake2 = anon.login("nobody_two", "wrong-password", "patient")
            self.assertEqual(off, fake2)
        finally:
            self.svc.auth.db.execute("UPDATE accounts SET active=1, failed=0 WHERE username IN ('pat_b','ther_b')")

    def test_unknown_user_also_locks(self):
        """不存在的帳號連續輸錯 5 次，也會出現一樣的「已鎖定」回應。"""
        self.svc.auth._ip_hits.clear()
        anon = Client(self.port)
        real = [anon.login("ther_b", "bad", "therapist") for _ in range(6)]
        fake = [anon.login("ghost_user", "bad", "therapist") for _ in range(6)]
        self.assertEqual([r[0] for r in real], [r[0] for r in fake])
        self.assertEqual(real[-1], fake[-1])
        self.assertEqual(real[-1][0], 429)
        self.svc.auth.db.execute("UPDATE accounts SET failed=0, locked_until=0 WHERE username='ther_b'")

    def test_ip_rate_limit(self):
        """同一來源 1 分鐘超過 20 次登入嘗試 → 429。"""
        self.svc.auth._ip_hits.clear()
        anon = Client(self.port)
        codes = [anon.login(f"spray{i}", "x", "patient")[0] for i in range(22)]
        self.assertIn(429, codes)
        self.svc.auth._ip_hits.clear()

    def test_sql_injection(self):
        """SQL 注入字串只會被當成一般文字。"""
        self.svc.auth._ip_hits.clear()
        anon = Client(self.port)
        for u in ("' OR '1'='1", "admin'--", "admin\" OR 1=1 --", "x'; DROP TABLE accounts; --"):
            self.assertEqual(anon.login(u, "' OR '1'='1", "therapist")[0], 401, u)
        adm = self._login("admin", "therapist")
        evil = "Robert'); DROP TABLE users;--"
        _, u = adm("/api/users", {"name": evil, "org_id": self.org_a})
        self.assertEqual(adm(f"/api/users/{u['id']}/summary")[1]["user"]["name"], evil)
        self.assertEqual(adm(f"/api/users/{self.ua}/trend?metric=sts5_time'--")[0], 200)
        self.assertGreater(len(adm("/api/users")[1]), 1)                   # 資料表還在

    # ------------------------------------------------------------------ 工作階段
    def test_session_cookie_flags_and_logout(self):
        self.svc.auth._ip_hits.clear()
        c = Client(self.port)
        c.login("pat_a", self.pw["pat_a"], "patient")
        ck = [x for x in c.jar if x.name == "lg_session"][0]
        self.assertGreaterEqual(len(ck.value), 40)                          # 256-bit 隨機 token
        self.assertTrue(ck.has_nonstandard_attr("HttpOnly"))
        self.assertEqual(ck.get_nonstandard_attr("SameSite"), "Strict")
        stolen = ck.value
        c("/api/auth/logout", {})
        thief = Client(self.port)
        self.assertEqual(self._with_cookie(thief, stolen, "/api/auth/me"), 401)   # 登出後偷來的 token 失效

    def test_password_change_kills_other_sessions(self):
        self.svc.auth._ip_hits.clear()
        a, b = Client(self.port), Client(self.port)
        a.login("pat_a", self.pw["pat_a"], "patient")
        b.login("pat_a", self.pw["pat_a"], "patient")
        self.assertEqual(a("/api/auth/password", {"old": self.pw["pat_a"], "new": "pa5678"})[0], 200)
        self.pw["pat_a"] = "pa5678"
        self.assertEqual(b("/api/auth/me")[0], 401)
        self.assertEqual(a("/api/auth/me")[0], 200)

    def test_cookie_refreshed_while_active(self):
        """治療師持續使用時，cookie 期限要跟著延長（不會用到一半被登出）。"""
        c = self._login("ther_a", "therapist")
        req = __import__("urllib.request").request.Request(f"http://127.0.0.1:{self.port}/api/auth/me")
        with c.op.open(req) as r:
            self.assertIn("Max-Age=1800", r.headers.get("Set-Cookie") or "")

    def _with_cookie(self, c, token, path):
        import urllib.request
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers={"Cookie": f"lg_session={token}"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    # ------------------------------------------------------------------ CSRF
    def test_csrf_content_type(self):
        """跨站表單或 no-cors fetch 只能送「簡單」Content-Type，全部要被擋（含夾帶 application/json 字樣的變形）。"""
        adm = self._login("admin", "therapist")
        for ct in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x",
                   "text/plain; charset=application/json", "text/plain;application/json"):
            self.assertEqual(adm("/api/orgs", {"name": "csrf"}, ctype=ct)[0], 415, ct)
        anon = Client(self.port)                                             # 登入 CSRF
        self.assertEqual(anon("/api/auth/login", {"username": "pat_a", "password": "x", "portal": "patient"},
                              ctype="text/plain; charset=application/json")[0], 415)

    # ------------------------------------------------------------------ 畸形請求
    def test_oversized_body_rejected(self):
        """宣稱 2 GB 的請求內容：立刻 413，不會把記憶體吃光或卡住。"""
        t0 = time.time()
        out = self.raw(b"POST /api/auth/login HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                       b"Content-Length: 2000000000\r\n\r\n")
        self.assertIn(b" 413 ", out.split(b"\r\n")[0])
        self.assertLess(time.time() - t0, 2.5)

    def test_bad_content_length(self):
        for cl in (b"-1", b"abc"):
            out = self.raw(b"POST /api/auth/login HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                           b"Content-Length: " + cl + b"\r\n\r\n{}")
            self.assertIn(b" 400 ", out.split(b"\r\n")[0], cl)

    def test_non_object_json(self):
        """JSON 不是物件、或格式錯：回 400，不是 500，也不洩漏程式內部訊息。"""
        anon = Client(self.port)
        for body in ([], "x", 3, None):
            code, r = anon("/api/auth/login", body) if body is not None else anon("/api/auth/login", {})
            self.assertIn(code, (400, 415), body)
        out = self.raw(b"POST /api/auth/login HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                       b"Content-Length: 5\r\n\r\n{bad}")
        self.assertIn(b" 400 ", out.split(b"\r\n")[0])
        self.assertNotIn(b"Traceback", out)
        self.assertNotIn(b"AttributeError", out)

    def test_slowloris(self):
        """只連線不送資料的連線，會在逾時後被伺服器關掉（避免執行緒被耗盡）。"""
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
            s.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n")                      # 故意不送結尾
            t0 = time.time()
            try:
                data = s.recv(100)
            except (ConnectionResetError, ConnectionAbortedError):
                data = b""
            self.assertEqual(data, b"")
            self.assertLess(time.time() - t0, 8)

    # ------------------------------------------------------------------ 靜態檔案
    def test_path_traversal(self):
        """各種 ../ 變形都拿不到伺服器程式碼或資料庫。"""
        for p in (b"/../lg/auth.py", b"/%2e%2e/lg/auth.py", b"/..%2flg%2fauth.py", b"/..\\lg\\auth.py",
                  b"/..%5clg%5cauth.py", b"/....//lg/auth.py", b"/../data/s.sqlite3", b"/../run.py",
                  b"/C:/Windows/win.ini", b"//etc/passwd"):
            out = self.raw(b"GET " + p + b" HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            self.assertNotIn(b"PBKDF2", out, p)
            self.assertNotIn(b"import ", out, p)
            self.assertNotIn(b"SQLite format", out, p)

    def test_security_headers(self):
        for path in (b"/", b"/api/health"):
            out = self.raw(b"GET " + path + b" HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n").decode("utf-8", "replace")
            for h in ("X-Content-Type-Options: nosniff", "X-Frame-Options: DENY",
                      "Content-Security-Policy: default-src 'self'", "frame-ancestors 'none'"):
                self.assertIn(h, out, f"{path} {h}")
            self.assertNotIn("unsafe-eval", out)

    def test_error_does_not_leak_internals(self):
        adm = self._login("admin", "therapist")
        code, r = adm("/api/users/99999999/summary")
        self.assertEqual(code, 404)
        self.assertNotIn("Traceback", json.dumps(r, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
