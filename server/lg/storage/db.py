"""SQLite 資料庫：使用者、量測、原始訊號（分層壓縮）、個人加權基準、週／月彙總、備註。

資料分三層（越舊、越不重要的資料，存得越精簡）：
  tier 0  完整原始訊號（肌電 1 kHz、IMU 100 Hz，無失真壓縮）
  tier 1  降解析度：50 Hz 包絡線＋25 Hz 傾角（約為原始的 3%）
  tier 2  只留特徵與判讀結果（每筆約數 KB，永久保存）
降級規則見 retention.py。
"""
from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np

from ..config import SETTINGS
from . import codec
from .weighted import DecayStats

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, birth_year INTEGER, sex TEXT,
  placement TEXT NOT NULL DEFAULT 'single_leg',
  family_contact TEXT, notes TEXT, created_at REAL NOT NULL);

CREATE TABLE IF NOT EXISTS sessions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id),
  device_id TEXT, started_at REAL NOT NULL, duration_s REAL,
  mode TEXT, arm_support INTEGER DEFAULT 0,
  n_reps INTEGER, sts5_time REAL, level TEXT, quality_frac REAL,
  features_json TEXT, result_json TEXT,
  labels_json TEXT, label_by TEXT, labeled_at REAL,
  importance REAL DEFAULT 1, pinned INTEGER DEFAULT 0,
  raw_tier INTEGER DEFAULT 2, raw_bytes INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_sessions_user_time ON sessions(user_id, started_at);

CREATE TABLE IF NOT EXISTS raw_blobs(
  session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, fs REAL, shape TEXT, codec TEXT, scale REAL DEFAULT 1,
  t0_us INTEGER DEFAULT 0, data BLOB, PRIMARY KEY(session_id, kind));

CREATE TABLE IF NOT EXISTS metric_state(
  user_id INTEGER NOT NULL, metric TEXT NOT NULL, arm_support INTEGER NOT NULL DEFAULT 0,
  mean REAL, s REAL, w REAL, n INTEGER, last_t REAL,
  PRIMARY KEY(user_id, metric, arm_support));

CREATE TABLE IF NOT EXISTS rollups(
  user_id INTEGER NOT NULL, metric TEXT NOT NULL, period TEXT NOT NULL, start REAL NOT NULL,
  arm_support INTEGER NOT NULL DEFAULT 0,
  n INTEGER, mean REAL, min REAL, max REAL, values_json TEXT,
  PRIMARY KEY(user_id, metric, period, start, arm_support));

CREATE TABLE IF NOT EXISTS organizations(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, created_at REAL);

-- 診治關係：哪位治療師（accounts.id）負責哪位長者（users.id）；一位長者可有多位治療師
CREATE TABLE IF NOT EXISTS care_team(
  user_id INTEGER NOT NULL, account_id INTEGER NOT NULL, added_at REAL,
  PRIMARY KEY(user_id, account_id));
CREATE INDEX IF NOT EXISTS ix_care_team_account ON care_team(account_id);

-- 治療師初評／定期複評（步驟 20 B1、E1）：label = normal／E1／E2／E3
CREATE TABLE IF NOT EXISTS assessments(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, kind TEXT NOT NULL,
  label TEXT NOT NULL, sts5_stopwatch_s REAL, grip_kg REAL, note TEXT,
  author TEXT, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_assess_user ON assessments(user_id, created_at);

-- 個人參數調整紀錄（步驟 20 E4）：誰、何時、改了什麼、原值→新值、原因
CREATE TABLE IF NOT EXISTS param_changes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, author TEXT, t REAL NOT NULL,
  param TEXT NOT NULL, old_value TEXT, new_value TEXT, reason TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_param_user ON param_changes(user_id, t);

CREATE TABLE IF NOT EXISTS notes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, session_id INTEGER,
  author TEXT, text TEXT, created_at REAL);
"""

DAY = 86400.0
# 追蹤趨勢的指標（加權基準＋週月彙總）
TRACKED = ["sts5_time", "rise_time_med", "ag_rms", "an_rms", "cci_rise", "ag_onset_ms",
           "ldlj_med", "ag_mdf_med", "ag_mdf_slope_pct", "quality_frac", "risk"]


def _clean(o):
    """把 NaN/Inf/numpy 型別轉成 JSON 可存的值。"""
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if not math.isfinite(float(o)) else float(o)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    return o


SLIM_DROP = ("advice_elder", "advice_therapist", "features", "reps")


def _slim(result: dict) -> dict:
    """存檔前去掉可重建的欄位（建議文字、與 features_json 重複的特徵），每筆省約一半空間。"""
    return {k: v for k, v in result.items() if k not in SLIM_DROP}


def _rehydrate(d: dict) -> dict:
    from ..analysis import advice
    res, fj = d.get("result") or {}, d.get("features") or {}
    res.setdefault("features", fj.get("features", {}))
    res.setdefault("reps", fj.get("reps", []))
    fnd = res.get("findings", [])
    res.setdefault("advice_elder", advice.build(fnd, "elder"))
    res.setdefault("advice_therapist", advice.build(fnd, "therapist", max_items=8))
    d["result"] = res
    return d


def dumps(o) -> str:
    return json.dumps(_clean(o), ensure_ascii=False, separators=(",", ":"))


def week_start(t: float) -> float:
    lt = time.localtime(t)
    day0 = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    return day0 - lt.tm_wday * DAY


def month_start(t: float) -> float:
    lt = time.localtime(t)
    return time.mktime((lt.tm_year, lt.tm_mon, 1, 0, 0, 0, 0, 0, -1))


class Store:
    def __init__(self, path: Path, half_life_days: float = 28, baseline: dict | None = None):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.half_life = half_life_days
        b = baseline or SETTINGS["baseline"]      # 基準期（步驟 19 錨點＋步驟 20 A4）
        self.fam_s, self.window_s = b["familiarization_days"] * DAY, b["window_days"] * DAY
        self.min_valid_days = b["min_valid_days"]
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self._migrate()
        self.db.commit()

    def _migrate(self):
        """舊版資料庫升級：長者加上所屬機構。"""
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(users)")}
        if "org_id" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN org_id INTEGER")
        if "baseline_reset_at" not in cols:      # 步驟 20：錨點重設時間、個人參數
            self.db.execute("ALTER TABLE users ADD COLUMN baseline_reset_at REAL")
        if "params_json" not in cols:
            self.db.execute("ALTER TABLE users ADD COLUMN params_json TEXT")
        if self.db.execute("SELECT 1 FROM users WHERE org_id IS NULL LIMIT 1").fetchone():
            self.db.execute("UPDATE users SET org_id=? WHERE org_id IS NULL", (self.default_org_id(),))

    # ------------------------------------------------------------------ 機構
    def default_org_id(self) -> int:
        with self.lock:
            r = self.db.execute("SELECT id FROM organizations ORDER BY id LIMIT 1").fetchone()
            if r:
                return r[0]
            return self.add_org("預設機構")

    def add_org(self, name: str) -> int:
        name = (name or "").strip()
        if not name:
            raise ValueError("請輸入機構名稱")
        with self.lock:
            if self.db.execute("SELECT 1 FROM organizations WHERE name=?", (name,)).fetchone():
                raise ValueError("已經有同名的機構")
            cur = self.db.execute("INSERT INTO organizations(name,created_at) VALUES(?,?)", (name, time.time()))
            self.db.commit()
            return cur.lastrowid

    def orgs(self) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute("""
              SELECT o.*, (SELECT COUNT(*) FROM users u WHERE u.org_id=o.id) AS n_users
              FROM organizations o ORDER BY o.id""").fetchall()]

    def org(self, oid: int) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM organizations WHERE id=?", (oid,)).fetchone()
        return dict(r) if r else None

    # ------------------------------------------------------------------ 診治關係
    def team(self, uid: int) -> list[int]:
        with self.lock:
            return [r[0] for r in self.db.execute("SELECT account_id FROM care_team WHERE user_id=? ORDER BY added_at", (uid,))]

    def add_team(self, uid: int, account_id: int):
        with self.lock:
            self.db.execute("INSERT OR IGNORE INTO care_team VALUES(?,?,?)", (uid, account_id, time.time()))
            self.db.commit()

    def remove_team(self, uid: int, account_id: int):
        with self.lock:
            self.db.execute("DELETE FROM care_team WHERE user_id=? AND account_id=?", (uid, account_id))
            self.db.commit()

    def patients_of(self, account_id: int) -> set[int]:
        with self.lock:
            return {r[0] for r in self.db.execute("SELECT user_id FROM care_team WHERE account_id=?", (account_id,))}

    # ------------------------------------------------------------------ 使用者
    def add_user(self, name, birth_year=None, sex=None, placement="single_leg", family_contact=None, notes=None,
                 org_id: int | None = None) -> int:
        org_id = org_id or self.default_org_id()
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO users(name,birth_year,sex,placement,family_contact,notes,created_at,org_id) VALUES(?,?,?,?,?,?,?,?)",
                (name, birth_year, sex, placement, family_contact, notes, time.time(), org_id))
            self.db.commit()
            return cur.lastrowid

    def users(self, only_ids: set[int] | None = None) -> list[dict]:
        """only_ids=None 代表全部（系統管理者）；否則只回傳這些長者。"""
        with self.lock:
            rows = self.db.execute("""
              SELECT u.*, o.name AS org_name,
                     (SELECT MAX(started_at) FROM sessions s WHERE s.user_id=u.id) AS last_session,
                     (SELECT level FROM sessions s WHERE s.user_id=u.id ORDER BY started_at DESC LIMIT 1) AS last_level,
                     (SELECT COUNT(*) FROM sessions s WHERE s.user_id=u.id) AS n_sessions
              FROM users u LEFT JOIN organizations o ON o.id=u.org_id ORDER BY u.id""").fetchall()
        out = [dict(r) for r in rows]
        return out if only_ids is None else [u for u in out if u["id"] in only_ids]

    def user(self, uid: int) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            return dict(r) if r else None

    # ------------------------------------------------------------------ 量測
    def add_session(self, user_id: int, started_at: float, result: dict, *, device_id="", mode="sts5",
                    arm_support=0, duration_s=None, raw: dict | None = None) -> int:
        f = result["features"]
        with self.lock:
            cur = self.db.execute(
                """INSERT INTO sessions(user_id,device_id,started_at,duration_s,mode,arm_support,n_reps,sts5_time,
                   level,quality_frac,features_json,result_json,importance) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (user_id, device_id, started_at, duration_s, mode, int(arm_support), f.get("n_reps"),
                 _clean(f.get("sts5_time")), result.get("level"), _clean(f.get("quality_frac")),
                 dumps({"features": f, "reps": result.get("reps", [])}), dumps(_slim(result)),
                 result.get("importance", 1.0)))
            sid = cur.lastrowid
            if raw:
                self._put_raw(sid, raw)
            self._update_metrics(user_id, started_at, f, result, int(arm_support))
            self.db.commit()
            return sid

    def _put_raw(self, sid: int, raw: dict):
        total = 0
        for kind, item in raw.items():
            arr = np.asarray(item["data"])
            blob = codec.encode(arr / item.get("scale", 1.0))
            total += len(blob)
            self.db.execute("INSERT OR REPLACE INTO raw_blobs VALUES(?,?,?,?,?,?,?,?)",
                            (sid, kind, item["fs"], json.dumps(list(arr.shape)), codec.CODEC,
                             item.get("scale", 1.0), int(item.get("t0_us", 0)), blob))
        tier = 0 if "emg" in raw else 1
        self.db.execute("UPDATE sessions SET raw_tier=?, raw_bytes=? WHERE id=?", (tier, total, sid))

    def get_raw(self, sid: int) -> dict:
        with self.lock:
            rows = self.db.execute("SELECT * FROM raw_blobs WHERE session_id=?", (sid,)).fetchall()
        out = {}
        for r in rows:
            arr = codec.decode(r["data"], tuple(json.loads(r["shape"]))).astype(float) * r["scale"]
            out[r["kind"]] = {"fs": r["fs"], "data": arr, "t0_us": r["t0_us"]}
        return out

    def session(self, sid: int) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if not r:
            return None
        d = dict(r)
        for k in ("features_json", "result_json", "labels_json"):
            d[k[:-5]] = json.loads(d.pop(k)) if d.get(k) else None
        return _rehydrate(d)

    def neighbors(self, user_id: int, started_at: float) -> tuple[int | None, int | None]:
        """同一位長者的前一筆（較早）與下一筆（較新）量測 id。"""
        with self.lock:
            prev = self.db.execute("SELECT id FROM sessions WHERE user_id=? AND started_at<? ORDER BY started_at DESC LIMIT 1",
                                   (user_id, started_at)).fetchone()
            nxt = self.db.execute("SELECT id FROM sessions WHERE user_id=? AND started_at>? ORDER BY started_at LIMIT 1",
                                  (user_id, started_at)).fetchone()
        return (prev[0] if prev else None), (nxt[0] if nxt else None)

    def sessions(self, user_id: int, t_from: float = 0, t_to: float = 1e12, limit: int = 1000) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                """SELECT id,user_id,started_at,duration_s,mode,arm_support,n_reps,sts5_time,level,quality_frac,
                          labels_json,raw_tier,raw_bytes,features_json FROM sessions
                   WHERE user_id=? AND started_at BETWEEN ? AND ? ORDER BY started_at DESC LIMIT ?""",
                (user_id, t_from, t_to, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["features"] = json.loads(d.pop("features_json") or "{}").get("features", {})
            d["labels"] = json.loads(d.pop("labels_json")) if d.get("labels_json") else None
            out.append(d)
        return out

    def count_sessions(self, user_id: int) -> int:
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM sessions WHERE user_id=?", (user_id,)).fetchone()[0]

    def first_session_at(self, user_id: int) -> float | None:
        with self.lock:
            return self.db.execute("SELECT MIN(started_at) FROM sessions WHERE user_id=?", (user_id,)).fetchone()[0]

    def label_session(self, sid: int, labels: list[str], by: str):
        with self.lock:
            self.db.execute("UPDATE sessions SET labels_json=?, label_by=?, labeled_at=?, importance=importance+2 WHERE id=?",
                            (json.dumps(labels), by, time.time(), sid))
            self.db.commit()

    def labeled_sessions(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT id, features_json, labels_json FROM sessions WHERE labels_json IS NOT NULL").fetchall()
        return [{"id": r["id"], "features": json.loads(r["features_json"])["features"],
                 "labels": json.loads(r["labels_json"])} for r in rows]

    def add_note(self, user_id: int, text: str, author: str, session_id: int | None = None):
        with self.lock:
            self.db.execute("INSERT INTO notes(user_id,session_id,author,text,created_at) VALUES(?,?,?,?,?)",
                            (user_id, session_id, author, text, time.time()))
            self.db.commit()

    def notes(self, user_id: int) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM notes WHERE user_id=? ORDER BY created_at DESC", (user_id,)).fetchall()]

    # ------------------------------------------------------------ 加權基準與彙總
    def baseline(self, user_id: int, arm_support: int = 0) -> dict[str, DecayStats]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM metric_state WHERE user_id=? AND arm_support=?",
                                   (user_id, arm_support)).fetchall()
        return {r["metric"]: DecayStats(r["mean"], r["s"], r["w"], r["n"], r["last_t"]) for r in rows}

    def _update_metrics(self, uid: int, t: float, f: dict, result: dict, arm: int):
        vals = {m: f.get(m) for m in TRACKED}
        vals["risk"] = result.get("risk")
        state = self.baseline(uid, arm)
        # 基準閘門：基準建立後（≥10 筆），被判為黃／紅燈的量測不更新基準，
        # 避免「慢慢變差」被加權平均吸收而看不出來；但仍寫入週／月彙總。
        flagged = result.get("level") in ("yellow", "red")
        # 熟悉期：第一次量測後 7 天內有練習效應，不納入基準（v3 設計）；錨點重設後沒有熟悉期
        fam_end = self.baseline_epoch(uid)[0]
        familiarizing = fam_end is not None and t < fam_end
        for m, x in vals.items():
            if x is None or not isinstance(x, (int, float)) or not math.isfinite(x):
                continue
            for period, start in (("week", week_start(t)), ("month", month_start(t))):
                self._rollup(uid, m, period, start, arm, float(x))
            if familiarizing or (flagged and state.get(m, DecayStats()).n >= 10):
                continue
            # 品質不好的量測不更新肌電基準
            if m in ("ag_rms", "an_rms", "cci_rise", "ag_onset_ms", "ag_mdf_med", "ag_mdf_slope_pct") \
                    and (f.get("quality_frac") or 0) < 0.6:
                continue
            st = state.get(m, DecayStats()).update(float(x), t, self.half_life)
            self.db.execute("INSERT OR REPLACE INTO metric_state VALUES(?,?,?,?,?,?,?,?)",
                            (uid, m, arm, st.mean, st.s, st.w, st.n, st.last_t))

    def reset_baseline(self, uid: int, t: float | None = None):
        """治療師確認長者狀態已長期改變（例如術後、換電極位置）時，重新建立基準：
        遞減基準清空；錨點基準從重設日起重新走 28 天基準期（期間振幅類顯示「建立中」）。"""
        with self.lock:
            self.db.execute("DELETE FROM metric_state WHERE user_id=?", (uid,))
            self.db.execute("UPDATE users SET baseline_reset_at=? WHERE id=?", (t or time.time(), uid))
            self.db.commit()

    # ------------------------------------------------------------ 基準期（步驟 19 錨點＋步驟 20 A4）
    def baseline_epoch(self, uid: int) -> tuple[float | None, float | None]:
        """（熟悉期結束＝基準期開始, 基準期名目結束）。重設過：從重設日起算、沒有熟悉期。"""
        with self.lock:
            r = self.db.execute("SELECT baseline_reset_at FROM users WHERE id=?", (uid,)).fetchone()
        start = r[0] if r and r[0] else None
        if start is None:
            first = self.first_session_at(uid)
            if first is None:
                return None, None
            start = first + self.fam_s
        return start, start + self.window_s

    def _window_sessions(self, uid: int, t: float, min_q: float) -> tuple[list[dict], float | None, float | None]:
        """基準期內的量測（t 之前）；有效天數不足時，基準期自動往後延長。"""
        start, end = self.baseline_epoch(uid)
        if start is None:
            return [], None, None
        with self.lock:
            rows = self.db.execute(
                "SELECT started_at, n_reps, quality_frac, features_json FROM sessions WHERE user_id=? AND started_at>=? AND started_at<? "
                "ORDER BY started_at", (uid, start, t)).fetchall()
        out, valid_days = [], set()
        for r in rows:
            if r["started_at"] >= end and len(valid_days) >= self.min_valid_days:
                break
            n_reps, q = r["n_reps"] or 0, r["quality_frac"] or 0
            day, ok = time.strftime("%Y-%m-%d", time.localtime(r["started_at"])), q >= min_q and n_reps >= 3
            if ok:
                valid_days.add(day)
            out.append({"day": day, "ok": ok, "n_reps": n_reps, "q": q, "features_json": r["features_json"]})
        return out, start, end

    def _status_of_window(self, rows: list[dict], start: float | None, end: float | None, t: float) -> dict:
        if start is None:
            return {"phase": "none", "valid_days": 0, "min_valid_days": self.min_valid_days, "ready": False,
                    "start": None, "end": None, "reject_rate": None, "sessions": 0, "rejected_sessions": 0}
        valid_days = len({r["day"] for r in rows if r["ok"]})
        reps = sum(r["n_reps"] for r in rows)
        rejected = sum(r["n_reps"] * (1 - r["q"]) for r in rows)
        ready = t >= end and valid_days >= self.min_valid_days
        phase = "familiarization" if t < start else "ready" if ready else "building"
        return {"phase": phase, "valid_days": valid_days, "min_valid_days": self.min_valid_days, "ready": ready,
                "start": start, "end": end, "sessions": len(rows),
                "rejected_sessions": sum(1 for r in rows if not r["ok"]),
                "reject_rate": round(rejected / reps, 3) if reps else None}

    def baseline_status(self, uid: int, t: float | None = None, min_q: float = 0.6) -> dict:
        """基準期狀態：熟悉期／建立中／已建立，有效天數，閘門剔除率（治療師頁顯示）。"""
        t = t or time.time()
        return self._status_of_window(*self._window_sessions(uid, t, min_q), t)

    ANCHOR_METRICS = ("ag_rms", "an_rms", "cci_rise", "ag_onset_ms", "an_minus_ag_onset_ms", "sts5_time")

    def anchor(self, uid: int, t: float | None = None, min_q: float = 0.6) -> dict:
        """錨點基準（固定）：基準期每日值的中位數＋1.4826×MAD（步驟 19）。基準期結束才有值。"""
        t = t or time.time()
        rows, start, end = self._window_sessions(uid, t, min_q)
        if not self._status_of_window(rows, start, end, t)["ready"]:
            return {}
        by_day: dict[str, dict[str, list]] = {m: {} for m in self.ANCHOR_METRICS}
        for r in rows:
            f = json.loads(r["features_json"] or "{}").get("features", {})
            for m, days in by_day.items():
                if f.get(m) is not None and (r["ok"] or m == "sts5_time"):     # 肌電指標只收通過品質閘門的量測
                    days.setdefault(r["day"], []).append(float(f[m]))
        out = {}
        for m, days in by_day.items():
            daily = [float(np.median(v)) for v in days.values()]
            if len(daily) >= 3:
                med = float(np.median(daily))
                out[m] = {"median": med, "sd": 1.4826 * float(np.median(np.abs(np.array(daily) - med))), "n_days": len(daily)}
        return out

    # ------------------------------------------------------------ 初評／複評、個人參數（步驟 20 B1、E）
    def add_assessment(self, uid: int, kind: str, label: str, author: str, sts5_stopwatch_s=None, grip_kg=None,
                       note: str = "", t: float | None = None) -> int:
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO assessments(user_id,kind,label,sts5_stopwatch_s,grip_kg,note,author,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (uid, kind, label, sts5_stopwatch_s, grip_kg, note, author, t or time.time()))
            self.db.commit()
            return cur.lastrowid

    def assessments(self, uid: int) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM assessments WHERE user_id=? ORDER BY created_at DESC", (uid,)).fetchall()]

    def assessment_at(self, uid: int, t: float | None = None) -> dict | None:
        """t 當時有效的最近一次初評／複評（之後的評估不影響之前的量測）。"""
        with self.lock:
            r = self.db.execute("SELECT * FROM assessments WHERE user_id=? AND created_at<=? ORDER BY created_at DESC LIMIT 1",
                                (uid, t or time.time())).fetchone()
        return dict(r) if r else None

    def user_params(self, uid: int) -> dict:
        with self.lock:
            r = self.db.execute("SELECT params_json FROM users WHERE id=?", (uid,)).fetchone()
        return json.loads(r[0]) if r and r[0] else {}

    def set_user_params(self, uid: int, params: dict):
        with self.lock:
            self.db.execute("UPDATE users SET params_json=? WHERE id=?", (json.dumps(params), uid))
            self.db.commit()

    def add_param_change(self, uid: int, author: str, param: str, old, new, reason: str, t: float | None = None):
        with self.lock:
            self.db.execute("INSERT INTO param_changes(user_id,author,t,param,old_value,new_value,reason) VALUES(?,?,?,?,?,?,?)",
                            (uid, author, t or time.time(), param, None if old is None else json.dumps(old, ensure_ascii=False),
                             None if new is None else json.dumps(new, ensure_ascii=False), reason))
            self.db.commit()

    def param_changes(self, uid: int) -> list[dict]:
        with self.lock:
            rows = [dict(r) for r in self.db.execute(
                "SELECT * FROM param_changes WHERE user_id=? ORDER BY t DESC", (uid,)).fetchall()]
        for r in rows:
            for k in ("old_value", "new_value"):
                r[k] = json.loads(r[k]) if r[k] else None
        return rows

    def _rollup(self, uid, m, period, start, arm, x):
        r = self.db.execute("SELECT * FROM rollups WHERE user_id=? AND metric=? AND period=? AND start=? AND arm_support=?",
                            (uid, m, period, start, arm)).fetchone()
        if r is None:
            n, mean, mn, mx, vals = 1, x, x, x, [x]
        else:
            n = r["n"] + 1
            mean = r["mean"] + (x - r["mean"]) / n
            mn, mx = min(r["min"], x), max(r["max"], x)
            vals = json.loads(r["values_json"] or "[]")
            if period == "week":           # 週：保留原始值（≤ 每天幾筆）以算中位數
                vals.append(x)
            else:                          # 月：只留計數統計，省空間
                vals = []
        self.db.execute("INSERT OR REPLACE INTO rollups VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (uid, m, period, start, arm, n, mean, mn, mx, json.dumps(vals) if vals else None))

    def rollups(self, uid: int, metric: str, period: str = "week", arm: int = 0,
                t_from: float = 0, t_to: float = 1e12) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                """SELECT start,n,mean,min,max,values_json FROM rollups WHERE user_id=? AND metric=? AND period=?
                   AND arm_support=? AND start BETWEEN ? AND ? ORDER BY start""",
                (uid, metric, period, arm, t_from, t_to)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            v = json.loads(d.pop("values_json") or "[]")
            d["median"] = float(np.median(v)) if v else d["mean"]
            out.append(d)
        return out

    # ------------------------------------------------------------------ 統計
    def stats(self) -> dict:
        with self.lock:
            tiers = self.db.execute("SELECT raw_tier, COUNT(*) n, SUM(raw_bytes) b FROM sessions GROUP BY raw_tier").fetchall()
            n_users = self.db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        size = self.path.stat().st_size if self.path.exists() else 0
        return {"users": n_users, "db_bytes": size,
                "tiers": {int(r["raw_tier"]): {"sessions": r["n"], "raw_bytes": r["b"] or 0} for r in tiers}}
