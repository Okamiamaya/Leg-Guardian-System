"""帳號、密碼與登入工作階段（只用 Python 標準函式庫）。

安全設計
- 密碼：PBKDF2-HMAC-SHA256、每個帳號獨立隨機 salt、20 萬次迭代；資料庫只存雜湊，看不到原密碼。
- 登入憑證：隨機 256-bit token，放在 HttpOnly + SameSite=Strict cookie（網頁程式讀不到、別的網站帶不走）；
  資料庫只存 token 的 SHA-256。
- 閒置逾時：治療師 30 分鐘、患者／家屬 7 天（長者不必天天登入）。
- 連續輸錯 5 次鎖定該帳號 5 分鐘；同一來源 IP 1 分鐘內最多嘗試 20 次。
- 角色：
    patient            長者／家屬，只能看自己的資料
    therapist          治療師，只能看「自己診治」的長者，以及同機構的治療師帳號
    therapist+is_admin 系統管理者（admin），可看所有機構、帳號、長者與存取紀錄
- 存取紀錄：登入、登出、查看個案、匯出資料都會記錄，只有系統管理者可查。
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

ITERATIONS = 200_000
IDLE_SECONDS = {"therapist": 30 * 60, "patient": 7 * 24 * 3600}
MAX_FAILS, LOCK_SECONDS = 5, 5 * 60
IP_WINDOW, IP_MAX = 60, 20

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  pw_hash TEXT NOT NULL, salt TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('patient','therapist')),
  user_id INTEGER REFERENCES users(id),
  display_name TEXT, must_change INTEGER DEFAULT 0, active INTEGER DEFAULT 1,
  org_id INTEGER, is_admin INTEGER DEFAULT 0,
  failed INTEGER DEFAULT 0, locked_until REAL DEFAULT 0,
  created_at REAL, last_login REAL);
CREATE TABLE IF NOT EXISTS auth_sessions(
  token_hash TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  created_at REAL, last_seen REAL, ip TEXT);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, account TEXT, action TEXT, target TEXT, ip TEXT);
"""


class AuthError(Exception):
    def __init__(self, msg: str, code: int = 401):
        super().__init__(msg)
        self.code = code


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), ITERATIONS).hex()
    return h, salt


def check_password_policy(password: str, role: str) -> None:
    """治療師：至少 8 碼且含英文與數字；患者：至少 6 碼（長者好記）。"""
    if role == "therapist":
        if len(password) < 8 or not any(c.isdigit() for c in password) or not any(c.isalpha() for c in password):
            raise AuthError("治療師密碼至少 8 碼，且要同時有英文字母和數字", 400)
    elif len(password) < 6:
        raise AuthError("密碼至少 6 碼", 400)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Auth:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.lock = store.lock
        with self.lock:
            self.db.executescript(SCHEMA)
            self._migrate()
            self.db.commit()
        self._ip_hits: dict[str, deque] = defaultdict(deque)
        self._ip_lock = threading.Lock()
        self._ghost: dict[str, dict] = {}      # 不存在帳號的錯誤次數（只放記憶體）

    def _migrate(self):
        """舊版資料庫升級：帳號加上機構與系統管理者旗標；把既有長者交給同機構的治療師。"""
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(accounts)")}
        fresh = "org_id" not in cols
        if fresh:
            self.db.execute("ALTER TABLE accounts ADD COLUMN org_id INTEGER")
        if "is_admin" not in cols:
            self.db.execute("ALTER TABLE accounts ADD COLUMN is_admin INTEGER DEFAULT 0")
        if fresh and self.db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]:
            # 舊版的 admin 帳號升為系統管理者
            self.db.execute("UPDATE accounts SET is_admin=1 WHERE username='admin' AND role='therapist'")
            org = self.store.default_org_id()
            self.db.execute("UPDATE accounts SET org_id=? WHERE role='therapist' AND is_admin=0 AND org_id IS NULL", (org,))
            self.db.execute("""UPDATE accounts SET org_id=(SELECT org_id FROM users WHERE users.id=accounts.user_id)
                               WHERE role='patient'""")
            # 升級前治療師看得到全部長者 → 升級後先把同機構長者都交給既有治療師，之後再由管理者調整
            now = time.time()
            for (aid,) in self.db.execute("SELECT id FROM accounts WHERE role='therapist' AND is_admin=0").fetchall():
                for (uid,) in self.db.execute("SELECT id FROM users WHERE org_id=?", (org,)).fetchall():
                    self.db.execute("INSERT OR IGNORE INTO care_team VALUES(?,?,?)", (uid, aid, now))

    # ------------------------------------------------------------ 帳號
    def create(self, username: str, password: str, role: str, user_id: int | None = None,
               display_name: str | None = None, must_change: bool = False,
               org_id: int | None = None, is_admin: bool = False) -> int:
        username = (username or "").strip()
        if not (3 <= len(username) <= 32) or not all(c.isalnum() or c in "._-" for c in username):
            raise AuthError("帳號需 3–32 個英文字母、數字或 . _ -", 400)
        check_password_policy(password, role)
        if role == "patient" and not user_id:
            raise AuthError("患者帳號必須對應一位長者", 400)
        if role == "patient":
            u = self.store.user(user_id)
            org_id = u["org_id"] if u else org_id
        elif not is_admin and not org_id:
            raise AuthError("治療師帳號必須指定所屬機構", 400)
        h, salt = hash_password(password)
        with self.lock:
            if self.db.execute("SELECT 1 FROM accounts WHERE username=?", (username,)).fetchone():
                raise AuthError("這個帳號已經有人使用", 400)
            cur = self.db.execute(
                """INSERT INTO accounts(username,pw_hash,salt,role,user_id,display_name,must_change,created_at,org_id,is_admin)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (username, h, salt, role, user_id, display_name or username, int(must_change), time.time(),
                 org_id, int(bool(is_admin) and role == "therapist")))
            self.db.commit()
            return cur.lastrowid

    def set_password(self, account_id: int, password: str, must_change: bool = False):
        acc = self.get(account_id)
        if not acc:
            raise AuthError("找不到帳號", 404)
        check_password_policy(password, acc["role"])
        h, salt = hash_password(password)
        with self.lock:
            self.db.execute("UPDATE accounts SET pw_hash=?, salt=?, must_change=?, failed=0, locked_until=0 WHERE id=?",
                            (h, salt, int(must_change), account_id))
            # 改密碼後，其他裝置上的登入全部失效
            self.db.execute("DELETE FROM auth_sessions WHERE account_id=?", (account_id,))
            self.db.commit()

    def get(self, account_id: int) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        return dict(r) if r else None

    def list(self, role: str | None = None, org_id: int | None = None) -> list[dict]:
        q = """SELECT a.id,a.username,a.role,a.user_id,a.display_name,a.active,a.last_login,a.created_at,
                      a.org_id,a.is_admin,o.name AS org_name
               FROM accounts a LEFT JOIN organizations o ON o.id=a.org_id WHERE 1=1"""
        args: list = []
        if role:
            q += " AND a.role=?"; args.append(role)
        if org_id is not None:
            q += " AND a.org_id=?"; args.append(org_id)
        with self.lock:
            return [dict(r) for r in self.db.execute(q + " ORDER BY a.is_admin DESC, a.org_id, a.id", args).fetchall()]

    def count_admins(self) -> int:
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM accounts WHERE is_admin=1 AND active=1").fetchone()[0]

    def for_user(self, user_id: int) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT id,username,last_login,active FROM accounts WHERE role='patient' AND user_id=?",
                                (user_id,)).fetchone()
        return dict(r) if r else None

    def set_active(self, account_id: int, active: bool):
        with self.lock:
            self.db.execute("UPDATE accounts SET active=? WHERE id=?", (int(active), account_id))
            if not active:
                self.db.execute("DELETE FROM auth_sessions WHERE account_id=?", (account_id,))
            self.db.commit()

    # ------------------------------------------------------------ 登入／登出
    def _ip_check(self, ip: str):
        now = time.time()
        with self._ip_lock:
            dq = self._ip_hits[ip]
            while dq and now - dq[0] > IP_WINDOW:
                dq.popleft()
            if len(dq) >= IP_MAX:
                raise AuthError("嘗試次數太多，請 1 分鐘後再試", 429)
            dq.append(now)

    def login(self, username: str, password: str, portal: str, ip: str = "") -> tuple[str, dict]:
        """成功回傳 (token, 帳號)。portal = 'patient' 或 'therapist'，帳號角色必須相符。"""
        self._ip_check(ip)
        username = (username or "").strip()
        with self.lock:
            r = self.db.execute("SELECT * FROM accounts WHERE username=?", (username,)).fetchone()
        now = time.time()
        # 不存在的帳號也記錄錯誤次數與鎖定，回應和真的帳號一模一樣（攻擊者無法用錯誤訊息列出有效帳號）
        acc = dict(r) if r else self._ghost.get(username.lower(), {"failed": 0, "locked_until": 0})
        if acc["locked_until"] > now:
            raise AuthError(f"密碼錯誤太多次，請 {int(acc['locked_until'] - now) // 60 + 1} 分鐘後再試", 429)
        h, _ = hash_password(password or "", acc.get("salt") or "00")   # 不存在也花同樣時間
        if r is None or not hmac.compare_digest(h, acc["pw_hash"]):
            failed = acc["failed"] + 1
            locked = now + LOCK_SECONDS if failed >= MAX_FAILS else 0
            if r is None:
                with self._ip_lock:
                    if len(self._ghost) > 5000:
                        self._ghost.clear()
                    self._ghost[username.lower()] = {"failed": 0 if locked else failed, "locked_until": locked}
            else:
                with self.lock:
                    self.db.execute("UPDATE accounts SET failed=?, locked_until=? WHERE id=?",
                                    (0 if locked else failed, locked, acc["id"]))
                    self.db.commit()
            self.audit(username, "login_fail", "no_such_user" if r is None else "bad_password", ip)
            raise AuthError("帳號或密碼錯誤" + (f"（已鎖定 {LOCK_SECONDS // 60} 分鐘）" if locked else
                                              f"（還可再試 {MAX_FAILS - failed} 次）"))
        if not acc["active"]:       # 密碼正確才告知已停用，避免洩漏帳號存在
            raise AuthError("此帳號已停用，請洽治療師", 403)
        if acc["role"] != portal:   # 系統管理者的 role 也是 therapist，從治療師入口登入
            self.audit(username, "login_fail", f"wrong_portal:{portal}", ip)
            raise AuthError("這是" + ("治療師" if acc["role"] == "therapist" else "長者／家屬") +
                            "帳號，請從另一個登入口登入", 403)
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.db.execute("UPDATE accounts SET failed=0, locked_until=0, last_login=? WHERE id=?", (now, acc["id"]))
            self.db.execute("INSERT INTO auth_sessions VALUES(?,?,?,?,?)", (_token_hash(token), acc["id"], now, now, ip))
            self.db.commit()
        self.audit(username, "login", portal, ip)
        return token, self.public(acc)

    def logout(self, token: str | None, ip: str = ""):
        acc = self.resolve(token, touch=False)
        if token:
            with self.lock:
                self.db.execute("DELETE FROM auth_sessions WHERE token_hash=?", (_token_hash(token),))
                self.db.commit()
        if acc:
            self.audit(acc["username"], "logout", "", ip)

    def resolve(self, token: str | None, touch: bool = True) -> dict | None:
        """cookie token → 帳號（逾時或無效回傳 None）。"""
        if not token:
            return None
        th = _token_hash(token)
        with self.lock:
            r = self.db.execute("""SELECT a.*, s.last_seen FROM auth_sessions s JOIN accounts a ON a.id=s.account_id
                                   WHERE s.token_hash=?""", (th,)).fetchone()
            if r is None:
                return None
            now = time.time()
            if not r["active"] or now - r["last_seen"] > IDLE_SECONDS[r["role"]]:
                self.db.execute("DELETE FROM auth_sessions WHERE token_hash=?", (th,))
                self.db.commit()
                return None
            if touch and now - r["last_seen"] > 30:
                self.db.execute("UPDATE auth_sessions SET last_seen=? WHERE token_hash=?", (now, th))
                self.db.commit()
        return self.public(dict(r))

    @staticmethod
    def public(acc: dict) -> dict:
        return {"id": acc["id"], "username": acc["username"], "role": acc["role"], "user_id": acc["user_id"],
                "name": acc["display_name"], "must_change": bool(acc["must_change"]),
                "org_id": acc.get("org_id"), "is_admin": bool(acc.get("is_admin")),
                "idle_seconds": IDLE_SECONDS[acc["role"]]}

    # ------------------------------------------------------------ 存取紀錄
    def audit(self, who: str, action: str, target: str = "", ip: str = ""):
        with self.lock:
            self.db.execute("INSERT INTO audit(t,account,action,target,ip) VALUES(?,?,?,?,?)",
                            (time.time(), who, action, str(target), ip))
            self.db.commit()

    def audit_log(self, limit: int = 100) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]


def random_password(n: int = 10) -> str:
    """產生易讀的隨機密碼（去掉 0/O、1/l 等容易混淆的字元），保證含英文與數字。"""
    letters, digits = "abcdefghjkmnpqrstuvwxyz", "23456789"
    while True:
        p = "".join(secrets.choice(letters + digits) for _ in range(n))
        if any(c in digits for c in p) and any(c in letters for c in p):
            return p
