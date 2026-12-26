"""HTTP API（標準函式庫 ThreadingHTTPServer，免安裝框架）＋ SSE 即時推播＋ 靜態 App。"""
from __future__ import annotations

import csv
import hmac
import io
import json
import logging
import math
import mimetypes
import os
import queue
import re
import ssl
import sys
import threading
import time
import traceback
from contextlib import suppress
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import numpy as np

from . import __version__, motion
from . import synthetic as S
from .analysis import training
from .analysis.engine import Analyzer, MODEL_PATH, personal_params
from .analysis.rules import CATALOG, REGIONS
from .auth import Auth, AuthError, check_password_policy, hash_password, random_password
from .config import APP_DIR, DATA_DIR, SETTINGS
from .hub import Hub
from .storage import Store, dumps
from .storage.db import DAY, TRACKED, month_start, week_start
from .storage.retention import compact

log = logging.getLogger("api")


def day_str(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


class Service:
    """把資料庫、裝置中樞、分析引擎組在一起。"""

    def __init__(self, cfg=SETTINGS, db_path=None, device_key: bytes | None = None, allow_unsigned: bool = False):
        self.cfg = cfg
        self.store = Store(db_path or DATA_DIR / cfg["storage"]["db_file"], cfg["storage"]["half_life_days"],
                           cfg["baseline"])
        self.analyzer = Analyzer(self.store, cfg)
        self.hub = Hub(cfg, on_session_done=self._on_recorded, device_key=device_key,
                       allow_unsigned=allow_unsigned)
        self.train_lock = threading.Lock()
        self.train_status = {"running": False}
        self.auth = Auth(self.store)
        self.first_login = self._bootstrap_admin()

    def _bootstrap_admin(self) -> dict | None:
        """沒有任何系統管理者時建立 admin 帳號，隨機密碼只顯示一次。"""
        if self.auth.count_admins():
            return None
        pw = random_password()
        name = "admin"
        while self.auth.db.execute("SELECT 1 FROM accounts WHERE username=?", (name,)).fetchone():
            name += "_"
        self.auth.create(name, pw, "therapist", display_name="系統管理者", must_change=True, is_admin=True)
        with suppress(OSError):
            (self.store.path.parent / "FIRST_LOGIN.txt").write_text(
                f"腿力守護者 第一次登入（治療師入口，系統管理者）\n帳號：{name}\n密碼：{pw}\n登入後系統會要求立刻改密碼；改完這個檔案會自動刪除。\n",
                encoding="utf-8")
        return {"username": name, "password": pw}

    # ---- 量測完成 → 分析 → 存檔 ----
    def _on_recorded(self, recorder, device):
        try:
            user = self.store.user(recorder.user_id)
            rec, raw = recorder.to_recording(device.cal)
            sid = self.process(user, rec, raw, recorder.started_at, device.id, recorder.mode, recorder.arm_support)
            self.hub.publish({"type": "session_done", "session_id": sid, "user_id": user["id"], "device": device.id})
        except Exception as e:  # noqa: BLE001
            log.exception("analysis failed")
            self.hub.publish({"type": "session_error", "device": device.id, "error": str(e)})

    def process(self, user, rec, raw, started_at, device_id="", mode="sts5", arm_support=0) -> int:
        result = self.analyzer.analyze(rec, user, arm_support, t=started_at)
        return self.store.add_session(user["id"], started_at, result, device_id=device_id, mode=mode,
                                      arm_support=arm_support, duration_s=rec.duration_s, raw=raw)

    def simulate(self, user_id: int, problems=(), severity=0.7, t: float | None = None, seed=None,
                 person: S.Person | None = None, keep_raw=True) -> int:
        user = self.store.user(user_id)
        rng = np.random.default_rng(seed)
        person = person or S.Person.random(np.random.default_rng(user_id))
        rec, _ = S.generate(person, S.SessionSpec(problems=set(problems), severity=severity), rng)
        raw = None
        if keep_raw:
            angle, _ = motion.tilt_from_imu(rec.acc_g, rec.gyr_dps, rec.fs_imu)
            imu = np.column_stack([np.rint(rec.acc_g * 1000), np.rint(rec.gyr_dps * 10),
                                   np.rint(angle * 100)]).astype(np.int16)
            raw = {"emg": {"data": rec.emg_uv, "fs": rec.fs_emg}, "imu": {"data": imu, "fs": rec.fs_imu}}
        return self.process(user, rec, raw, t or time.time(), "SIM", "sts5", 0)

    # ---- 長者／家屬摘要 ----
    def summary(self, uid: int) -> dict:
        user = self.store.user(uid)
        if not user:
            raise KeyError("user")
        recent = self.store.sessions(uid, limit=30)
        latest = self.store.session(recent[0]["id"]) if recent else None
        base = self.store.baseline(uid)
        now = time.time()
        weeks = self.weekly(uid, "sts5_time", 12)
        risk_w = self.weekly(uid, "risk", 12)
        quad_w = self.weekly(uid, "ag_rms", 12)
        bq = base.get("ag_rms")
        quad_idx = [{"start": w["start"], "value": round(100 * w["median"] / bq.mean)} for w in quad_w] if bq and bq.mean else []

        # v3 週判讀：當週中位數相對基準的 z（以標準誤換算），連續 2 週 > 2 → 紅燈
        wz = []
        st = base.get("sts5_time")
        for w in weeks:
            if st and st.n >= 10 and w["n"] >= 3:
                se = max(st.sd, 0.05 * st.mean) * 1.2533 / math.sqrt(w["n"])
                wz.append(round(min(6, max(-6, (w["median"] - st.mean) / se)), 2))
            else:
                wz.append(None)
        zt = personal_params(self.cfg, self.store.user_params(uid))["z_threshold"]   # E2 個人 z 門檻
        weekly_flag = "red" if len(wz) >= 2 and all(z is not None and z > zt for z in wz[-2:]) else \
            "yellow" if wz and wz[-1] is not None and wz[-1] > zt else None

        level = latest["result"]["level"] if latest else "gray"
        order = ["gray", "building", "green", "yellow", "red"]
        if weekly_flag and order.index(weekly_flag) > order.index(level):
            level = weekly_flag
        this_week = [day_str(s["started_at"]) for s in recent if now - s["started_at"] < 7 * DAY]
        res = latest["result"] if latest else {}
        return {
            "user": user, "level": level, "weekly_flag": weekly_flag,
            "latest": {"id": latest["id"], "started_at": latest["started_at"], "level": res.get("level"),
                       "level_text": res.get("level_text"), "regions": res.get("regions"),
                       "findings": [{"code": f["code"], "name": f["name"], "p": f["p"]} for f in res.get("findings", [])],
                       "advice": res.get("advice_elder"), "sts5_time": latest["sts5_time"],
                       "status": res.get("status"), "calibration_warnings": res.get("calibration_warnings", []),
                       "n_reps": latest["n_reps"]} if latest else None,
            "trend": {"sts5": [{"start": w["start"], "value": round(w["median"], 2)} for w in weeks],
                      "sts5_z": wz, "risk": [{"start": w["start"], "value": round(w["mean"], 2)} for w in risk_w],
                      "quad_index": quad_idx,
                      "baseline_sts5": round(st.mean, 2) if st and st.n >= 3 else None},
            "recent": [{"id": s["id"], "started_at": s["started_at"], "level": s["level"],
                        "sts5_time": s["sts5_time"]} for s in recent[:10]],
            "this_week_count": len(this_week), "week_days": len(set(this_week)), "today_done": day_str(now) in this_week,
            "baseline_status": self.store.baseline_status(uid, now, self.cfg["quality"].get("min_session_quality", 0.6)),
            "assessment": self.store.assessment_at(uid, now), "review": self.review_info(uid, now),
            "regions_catalog": REGIONS,
        }

    def review_info(self, uid: int, now: float | None = None) -> dict:
        """E1 定期複評：從第一次量測（或錨點重設日）起每 28 天一次 → 第 5、9、13… 週到期。"""
        now = now or time.time()
        every = self.cfg["baseline"]["review_every_days"] * DAY
        u = self.store.user(uid) or {}
        t0 = u.get("baseline_reset_at") or self.store.first_session_at(uid)
        assess = self.store.assessments(uid)
        if t0 is None:
            return {"due": False, "schedule": [], "has_initial": bool(assess)}
        sched = []
        for k in range(1, int((now - t0) // every) + 1):
            due_at = t0 + k * every
            done = [a for a in assess if due_at - 7 * DAY <= a["created_at"] < due_at + every - 7 * DAY]
            sched.append({"week": round(k * every / (7 * DAY)) + 1, "due_at": due_at,
                          "done_at": min(a["created_at"] for a in done) if done else None})
        due = bool(sched) and sched[-1]["done_at"] is None
        return {"due": due, "schedule": sched, "has_initial": bool(assess),
                "next_due_at": t0 + (len(sched) + 1) * every}

    def warroom(self, only_ids: set[int] | None) -> dict:
        """治療師戰情室：每位個案一格（最新燈號、關鍵數字、狀態、14 次起立時間迷你圖）＋總覽。"""
        now = time.time()
        tiles = []
        for u in self.store.users(only_ids):
            uid = u["id"]
            recent = self.store.sessions(uid, limit=14)
            latest = self.store.session(recent[0]["id"]) if recent else None
            res = (latest or {}).get("result") or {}
            f = res.get("features") or {}
            a = self.store.assessment_at(uid, now)
            first = self.store.first_session_at(uid)
            tiles.append({
                "id": uid, "name": u["name"], "birth_year": u["birth_year"], "sex": u["sex"],
                "level": res.get("level") or ("gray" if not latest else latest.get("level")),
                "last_session": latest["started_at"] if latest else None,
                "n_sessions": u["n_sessions"],
                "sts5_time": f.get("sts5_time"), "ag_rel": f.get("ag_rel") if res.get("amp_ready") else None,
                "ag_onset_ms": f.get("ag_onset_ms"), "cci": f.get("cci_rise") if res.get("amp_ready") else None,
                "quality": f.get("quality_frac"),
                "status": res.get("status"), "label": a["label"] if a else None,
                "baseline": self.store.baseline_status(uid, now),
                "review_due": self.review_info(uid, now)["due"],
                "findings": [{"code": x["code"], "name": x["name"], "p": x["p"], "preliminary": x.get("preliminary", False)}
                             for x in res.get("findings", [])][:3],
                "week_days": len({day_str(s["started_at"]) for s in recent if now - s["started_at"] < 7 * DAY}),
                "spark": [s["sts5_time"] for s in recent][::-1],
                "calibration_warnings": res.get("calibration_warnings", []),
                "days_followed": int((now - first) // DAY) + 1 if first else 0,
            })
        rank = {"red": 0, "yellow": 1, "building": 3, "green": 4, "gray": 5}
        tiles.sort(key=lambda x: (rank.get(x["level"], 5) - (1.5 if x["review_due"] else 0), -(x["last_session"] or 0)))
        cnt = lambda pred: sum(1 for x in tiles if pred(x))   # noqa: E731
        level_n = lambda lv: cnt(lambda x: x["level"] == lv)   # noqa: E731
        return {"time": now, "tiles": tiles, "kpi": {
            "total": len(tiles), "red": level_n("red"), "yellow": level_n("yellow"), "green": level_n("green"), "building": level_n("building"),
            "review_due": cnt(lambda x: x["review_due"]),
            "today": cnt(lambda x: x["last_session"] and day_str(x["last_session"]) == day_str(now)),
            "stale": cnt(lambda x: not x["last_session"] or now - x["last_session"] > 7 * DAY),
            "improving": cnt(lambda x: (x["status"] or {}).get("key") == "better"),
            "worse": cnt(lambda x: (x["status"] or {}).get("key") == "worse"),
        }}

    def weekly(self, uid, metric, n_weeks):
        return self.store.rollups(uid, metric, "week", t_from=time.time() - n_weeks * 7 * DAY)

    def trend(self, uid, metric, period="week", days=365):
        t0 = time.time() - days * DAY
        pts = [{"t": s["started_at"], "v": (s["features"] or {}).get(metric) if metric != "sts5_time" else s["sts5_time"],
                "level": s["level"], "id": s["id"], "q": s["quality_frac"]}
               for s in self.store.sessions(uid, t0, limit=5000)][::-1]
        # E5：調參日畫直線；週／月彙總在調參日切開，前後不混算
        marks = [{"t": c["t"], "param": c["param"], "reason": c["reason"]} for c in self.store.param_changes(uid)]
        cuts = sorted(m["t"] for m in marks)
        groups: dict = {}
        for p in pts:
            if p["v"] is None:
                continue
            seg = sum(1 for c in cuts if c <= p["t"])
            start = week_start(p["t"]) if period == "week" else month_start(p["t"])
            groups.setdefault((seg, start), []).append(p)
        roll = []
        for (seg, start), g in sorted(groups.items()):
            v = [p["v"] for p in g]
            roll.append({"start": max(start, cuts[seg - 1]) if seg else start, "segment": seg, "n": len(v),
                         "mean": float(np.mean(v)), "median": float(np.median(v)), "min": min(v), "max": max(v)})
        b = self.store.baseline(uid).get(metric)
        a = self.store.anchor(uid).get(metric)
        return {"metric": metric, "period": period, "rollups": roll, "points": pts, "marks": marks,
                "baseline": {"mean": b.mean, "sd": b.sd, "n": b.n} if b else None,
                "anchor": a}

    def export_csv(self, uid) -> str:
        cols = ["id", "started_at", "level", "n_reps", "sts5_time", "quality_frac"] + \
               [m for m in TRACKED if m not in ("sts5_time", "quality_frac", "risk")] + ["labels"]
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(cols)
        for s in self.store.sessions(uid, limit=100000)[::-1]:
            f = s["features"]
            row = [s["id"], time.strftime("%Y-%m-%d %H:%M", time.localtime(s["started_at"])), s["level"],
                   s["n_reps"], s["sts5_time"], s["quality_frac"]]
            row += [f.get(m) for m in cols[6:-1]] + [";".join(s["labels"] or [])]
            w.writerow(row)
        return "﻿" + buf.getvalue()   # BOM：Excel 開中文不亂碼

    def retrain(self):
        if not self.train_lock.acquire(blocking=False):
            return False

        def job():
            try:
                self.train_status = {"running": True, "started": time.time()}
                m = training.train(self.store, log=lambda s: log.info(s))
                m.save(MODEL_PATH)
                self.analyzer.reload_model()
                self.train_status = {"running": False, "finished": time.time(), "meta": m.meta}
            except Exception as e:  # noqa: BLE001
                self.train_status = {"running": False, "error": str(e)}
            finally:
                self.train_lock.release()
        threading.Thread(target=job, daemon=True).start()
        return True


# ===========================================================================
# HTTP
# ===========================================================================
PUBLIC, LOGGED_IN, THERAPIST, ADMIN = "public", "any", "therapist", "admin"
ROUTES: list[tuple[str, re.Pattern, str, str]] = []
COOKIE = "lg_session"
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                               "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                               "form-action 'self'; object-src 'none'",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
MIME = {".js": "text/javascript", ".webmanifest": "application/manifest+json"}   # Windows 登錄檔有時把 .js 對應成 text/plain
MAX_BODY = 1 << 20          # API 請求內容上限 1 MB（防止送超大內容耗盡記憶體）


class HttpError(Exception):
    def __init__(self, msg: str, code: int = 400):
        super().__init__(msg)
        self.code = code


def route(method: str, pattern: str, access: str = LOGGED_IN):
    """access：public（不用登入）、any（登入即可）、therapist（治療師或管理者）、admin（限系統管理者）。
    另外每個碰到長者資料的處理函式都要呼叫 self._own(uid) 檢查「是不是自己／自己診治的個案」。"""
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn.__name__, access))
        return fn
    return deco


class Handler(BaseHTTPRequestHandler):
    svc: Service = None  # type: ignore
    secure = False                      # HTTPS 時設 True（cookie 加 Secure）
    hsts = False                        # 自備正式網域憑證時設 True
    server_version = "LegGuardian"
    sys_version = ""                    # 不對外透露 Python 版本
    timeout = 60                        # 連線 60 秒沒送資料就關閉（防 Slowloris 耗盡執行緒）
    me: dict | None = None
    _raw: bytes | None = None

    def log_message(self, fmt, *args):
        log.debug(fmt, *args)

    def handle(self):
        # 瀏覽器關分頁、手機切到背景、SSE 重新連線時，連線會被對方中斷；這是正常現象，不印錯誤
        with suppress(ConnectionError, TimeoutError):
            super().handle()

    # ---- 回應工具 ----
    def end_headers(self):
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        if self.hsts and re.fullmatch(r"[\w-]+(\.[\w-]+)*\.[A-Za-z]{2,}(:\d+)?", self.headers.get("Host") or ""):
            self.send_header("Strict-Transport-Security", "max-age=31536000")     # 只對正式網域，不影響 localhost
        self.send_header("X-LG-Version", __version__)   # 網頁用來發現自己是舊版，自動重新載入
        super().end_headers()

    def _json(self, obj, code=200, cookie: str | None = None):
        body = dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cookie is None and self.me and self._token():
            cookie = self._cookie(self._token(), self.me["idle_seconds"])   # 使用中就延長 cookie 期限
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def _cookie(self, token: str, max_age: int) -> str:
        return (f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}"
                + ("; Secure" if self.secure else ""))

    def _read_raw(self) -> bytes:
        """讀完請求內容（只讀一次）。先讀完再回應，否則 Windows 關連線時會送 RST，瀏覽器收不到 401 等回應。"""
        if self._raw is None:
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0:
                self.close_connection = True
                raise HttpError("Content-Length 錯誤", 400)
            if n > MAX_BODY:
                self.close_connection = True        # 內容沒讀完，這條連線不能再用
                raise HttpError("資料太大", 413)
            self._raw = self.rfile.read(n) if n else b""
        return self._raw

    def _body(self) -> dict:
        try:
            b = json.loads(self._read_raw() or b"{}")
        except (ValueError, UnicodeDecodeError):
            raise HttpError("JSON 格式錯誤", 400) from None
        if not isinstance(b, dict):
            raise HttpError("JSON 格式錯誤", 400)
        return b

    def _q(self) -> dict:
        return {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}

    def _ip(self) -> str:
        return self.client_address[0] if self.client_address else ""

    def _token(self) -> str | None:
        c = SimpleCookie(self.headers.get("Cookie") or "")
        return c[COOKIE].value if COOKIE in c else None

    # ---- 權限 ----
    def _own(self, uid) -> int:
        """患者：只能存取自己；治療師：只能存取自己診治的長者；系統管理者：全部。通過檢查才回傳長者 id。"""
        uid, allowed = int(uid), self._visible_ids()
        if allowed is not None and uid not in allowed:
            raise AuthError("這位長者不是您診治的個案" if self.me["role"] == "therapist" else "沒有權限查看其他人的資料", 403)
        return uid

    def _visible_ids(self):
        """None＝全部（管理者）；否則為可見長者 id 集合。"""
        if self.me["is_admin"]:
            return None
        if self.me["role"] == "therapist":
            return self.svc.store.patients_of(self.me["id"])
        return {self.me["user_id"]}

    def _manageable_account(self, aid: int) -> dict:
        """治療師只能管理「自己診治的長者」的帳號；管理者可管理全部。"""
        acc = self.svc.auth.get(int(aid))
        if not acc:
            raise AuthError("找不到帳號", 404)
        if self.me["is_admin"]:
            return acc
        if acc["role"] == "patient" and acc["user_id"] in self.svc.store.patients_of(self.me["id"]):
            return acc
        raise AuthError("只能管理您診治個案的帳號；治療師帳號請洽系統管理者", 403)

    def _audit(self, action: str, target=""):
        self.svc.auth.audit(self.me["username"] if self.me else "-", action, target, self._ip())

    # ---- 分派 ----
    def _dispatch(self, method):
        path = urlparse(self.path).path
        for m, rx, name, access in ROUTES:
            mt = rx.match(path)
            if m != method or not mt:
                continue
            try:
                self.me, self._raw = None, None
                if method == "POST":
                    self._read_raw()
                if access != PUBLIC:
                    self.me = self.svc.auth.resolve(self._token())
                    if not self.me:
                        raise AuthError("請先登入", 401)
                    if access == THERAPIST and self.me["role"] != "therapist":
                        raise AuthError("只有治療師可以使用", 403)
                    if access == ADMIN and not self.me["is_admin"]:
                        raise AuthError("只有系統管理者可以使用", 403)
                    if self.me["must_change"] and name not in ("auth_me", "auth_password", "auth_logout"):
                        raise AuthError("請先修改密碼", 403)
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if method == "POST" and ctype != "application/json":
                    raise AuthError("格式錯誤", 415)       # 擋掉跨站表單與 no-cors fetch（CSRF）
                return getattr(self, name)(*mt.groups())
            except ConnectionError:
                return      # 瀏覽器已關閉或重新整理，不需要回應
            except AuthError as e:
                return self._json({"error": str(e), "auth": True}, e.code)
            except HttpError as e:
                return self._json({"error": str(e)}, e.code)
            except KeyError as e:
                return self._json({"error": f"找不到：{e}"}, 404)
            except (ValueError, RuntimeError) as e:
                return self._json({"error": str(e)}, 400)
            except Exception:  # noqa: BLE001
                traceback.print_exc()                    # 細節只印在伺服器視窗，不回傳給瀏覽器
                return self._json({"error": "伺服器內部錯誤，請稍後再試"}, 500)
        if method == "GET" and not path.startswith("/api/"):
            return self._static(path)
        self._json({"error": "not found"}, 404)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _static(self, path):
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        f = (APP_DIR / rel).resolve()
        if not f.is_relative_to(APP_DIR.resolve()) or not f.is_file():
            f = APP_DIR / "index.html"
        data = f.read_bytes()
        ctype = MIME.get(f.suffix) or mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text") else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")   # 每次都向伺服器確認，更新程式後不會卡在舊版
        self.end_headers()
        self.wfile.write(data)

    # ================================================================ 登入
    @route("POST", "/api/auth/login", PUBLIC)
    def auth_login(self):
        b = self._body()
        portal = b.get("portal")
        if portal not in ("patient", "therapist"):
            raise ValueError("登入口錯誤")
        token, acc = self.svc.auth.login(b.get("username", ""), b.get("password", ""), portal, self._ip())
        self._json({"ok": True, "me": acc}, cookie=self._cookie(token, acc["idle_seconds"]))

    @route("POST", "/api/auth/logout", PUBLIC)
    def auth_logout(self):
        self.svc.auth.logout(self._token(), self._ip())
        self._json({"ok": True}, cookie=self._cookie("", 0))

    @route("GET", "/api/auth/me")
    def auth_me(self):
        self._json(self.me)

    @route("POST", "/api/auth/password")
    def auth_password(self):
        b = self._body()
        acc = self.svc.auth.get(self.me["id"])
        if not hmac.compare_digest(hash_password(b.get("old", ""), acc["salt"])[0], acc["pw_hash"]):
            raise AuthError("目前的密碼不正確", 400)
        if b.get("old") == b.get("new"):
            raise AuthError("新密碼不能和舊密碼相同", 400)
        self.svc.auth.set_password(self.me["id"], b.get("new", ""))
        self._audit("change_password")
        if self.me["username"] == "admin":
            with suppress(OSError):
                (self.svc.store.path.parent / "FIRST_LOGIN.txt").unlink(missing_ok=True)
        # 改密碼會讓所有登入失效 → 直接幫目前這個裝置重新登入
        token, me = self.svc.auth.login(self.me["username"], b.get("new", ""), self.me["role"], self._ip())
        self._json({"ok": True, "me": me}, cookie=self._cookie(token, me["idle_seconds"]))

    # ================================================================ 帳號管理（治療師）
    @route("GET", "/api/accounts", THERAPIST)
    def accounts(self):
        """管理者：所有帳號；治療師：同機構的治療師帳號。"""
        if self.me["is_admin"]:
            rows = self.svc.auth.list()
            names = {u["id"]: u["name"] for u in self.svc.store.users()}
            for r in rows:
                r["user_name"] = names.get(r["user_id"])
        else:
            rows = [r for r in self.svc.auth.list("therapist", self.me["org_id"]) if not r["is_admin"]]
        self._json(rows)

    @route("POST", "/api/accounts", THERAPIST)
    def account_create(self):
        b = self._body()
        role = b.get("role", "patient")
        if role == "therapist":
            if not self.me["is_admin"]:
                raise AuthError("治療師帳號只能由系統管理者建立", 403)
            is_admin = bool(b.get("is_admin"))
            org_id = None if is_admin else int(b.get("org_id") or 0)
            if not is_admin and not self.svc.store.org(org_id):
                raise AuthError("請選擇所屬機構", 400)
            aid = self.svc.auth.create(b.get("username", ""), b.get("password", ""), "therapist", None,
                                       b.get("display_name"), must_change=True, org_id=org_id, is_admin=is_admin)
        else:
            uid = int(b.get("user_id") or 0)
            if not self.svc.store.user(uid):
                raise AuthError("找不到這位長者", 400)
            self._own(uid)
            if self.svc.auth.for_user(uid):
                raise AuthError("這位長者已經有登入帳號，請改用「重設密碼」", 400)
            aid = self.svc.auth.create(b.get("username", ""), b.get("password", ""), "patient", uid,
                                       b.get("display_name"), must_change=bool(b.get("must_change", False)))
        self._audit("create_account", f"{role}:{b.get('username')}")
        self._json({"id": aid})

    @route("POST", r"/api/accounts/(\d+)/password", THERAPIST)
    def account_reset(self, aid):
        acc = self._manageable_account(aid)
        b = self._body()
        self.svc.auth.set_password(acc["id"], b.get("password", ""),
                                   must_change=bool(b.get("must_change", acc["role"] == "therapist")))
        self._audit("reset_password", acc["username"])
        self._json({"ok": True})

    @route("POST", r"/api/accounts/(\d+)/active", THERAPIST)
    def account_active(self, aid):
        acc = self._manageable_account(aid)
        if acc["id"] == self.me["id"]:
            raise AuthError("不能停用自己的帳號", 400)
        active = bool(self._body().get("active"))
        if not active and acc["is_admin"] and self.svc.auth.count_admins() <= 1:
            raise AuthError("至少要保留一位系統管理者", 400)
        self.svc.auth.set_active(acc["id"], active)
        self._audit("set_active", f"{acc['username']}={'on' if active else 'off'}")
        self._json({"ok": True})

    @route("GET", "/api/audit", ADMIN)
    def audit(self):
        self._json(self.svc.auth.audit_log(int(self._q().get("limit", 100))))

    # ================================================================ 機構
    @route("GET", "/api/orgs", THERAPIST)
    def orgs(self):
        rows = self.svc.store.orgs()
        if not self.me["is_admin"]:
            rows = [o for o in rows if o["id"] == self.me["org_id"]]
        self._json(rows)

    @route("POST", "/api/orgs", ADMIN)
    def org_create(self):
        oid = self.svc.store.add_org(self._body().get("name", ""))
        self._audit("create_org", oid)
        self._json({"id": oid})

    # ================================================================ 系統
    @route("GET", "/api/health", PUBLIC)
    def health(self):
        self._json({"ok": True, "version": __version__, "time": time.time(), "catalog": CATALOG, "regions": REGIONS})

    @route("GET", "/api/events")
    def events(self):
        """Server-Sent Events。患者只會收到裝置即時資料與「自己的」量測通知。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q = self.svc.hub.subscribe()
        last_check = time.time()
        allowed = self._visible_ids()             # None＝管理者看全部
        try:
            self.wfile.write(b": hello\n\n")
            self.wfile.flush()
            while True:
                try:
                    msg = q.get(timeout=15)
                    if allowed is not None:
                        uid = json.loads(msg).get("user_id")
                        if uid is not None and uid not in allowed:
                            continue
                    self.wfile.write(f"data: {msg}\n\n".encode())
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                if time.time() - last_check > 60:          # 登出或逾時後中斷推播
                    last_check = time.time()
                    if not self.svc.auth.resolve(self._token(), touch=False):
                        break
                    allowed = self._visible_ids()      # 診治名單可能有變
        except OSError:
            pass
        finally:
            self.svc.hub.unsubscribe(q)

    # ================================================================ 裝置
    @route("GET", "/api/devices")
    def devices(self):
        self._json(self.svc.hub.device_list())

    @route("GET", "/api/devices/blocked")
    def devices_blocked(self):
        """最近 15 秒內沒通過身分驗證的裝置：讓「找不到裝置」時能說明原因。"""
        self._json(self.svc.hub.blocked_recent())

    def _device_guard(self, dev: str):
        """裝置正在幫某位長者量測時，只有能存取那位長者的人可以控制它。"""
        d = self.svc.hub.devices.get(dev)
        if d and d.recording:
            self._own(d.recorder.user_id)

    @route("POST", r"/api/devices/(\w+)/calibrate")
    def calibrate(self, dev):
        self._device_guard(dev)
        if not self.svc.hub.send(dev, "CAL"):
            raise KeyError(dev)
        self._json({"ok": True, "seconds": 3})

    @route("POST", r"/api/devices/(\w+)/monitor")
    def monitor(self, dev):
        """訊號偵測（不存紀錄）：on=true 開始／續約，on=false 停止。"""
        self._device_guard(dev)
        if self._body().get("on", True):
            self.svc.hub.start_monitor(dev)
        else:
            self.svc.hub.stop_monitor(dev)
        self._json({"ok": True})

    # ================================================================ 長者資料
    @route("GET", "/api/users", THERAPIST)
    def users(self):
        """治療師：只列出自己診治的長者；管理者：全部。"""
        rows = self.svc.store.users(self._visible_ids())
        names = {a["id"]: a["display_name"] for a in self.svc.auth.list("therapist")}
        for u in rows:
            a = self.svc.auth.for_user(u["id"])
            u["account"] = a["username"] if a else None
            u["therapists"] = [names.get(t, "?") for t in self.svc.store.team(u["id"])]
            u["review_due"] = self.svc.review_info(u["id"])["due"]
            u["baseline_label"] = (self.svc.store.assessment_at(u["id"]) or {}).get("label")
            u["baseline_phase"] = self.svc.store.baseline_status(u["id"])["phase"]
        self._json(rows)

    @route("GET", "/api/warroom", THERAPIST)
    def warroom(self):
        if self._q().get("auto") != "1":          # 自動更新不寫入存取紀錄，避免洗版
            self._audit("view_warroom")
        self._json(self.svc.warroom(self._visible_ids()))

    @route("POST", "/api/users", THERAPIST)
    def add_user(self):
        b = self._body()
        if not (b.get("name") or "").strip():
            raise ValueError("請輸入姓名")
        acc = b.get("account") or {}
        if acc:   # 先檢查帳密，避免建立了長者卻建不了帳號
            check_password_policy(acc.get("password", ""), "patient")
        if self.me["is_admin"]:
            org_id = int(b.get("org_id") or 0)
            if not self.svc.store.org(org_id):
                raise ValueError("請選擇長者所屬的機構")
        else:
            org_id = self.me["org_id"]
        uid = self.svc.store.add_user(b["name"].strip(), b.get("birth_year"), b.get("sex"),
                                      b.get("placement", "single_leg"), b.get("family_contact"), b.get("notes"),
                                      org_id=org_id)
        if not self.me["is_admin"]:
            self.svc.store.add_team(uid, self.me["id"])          # 建立者自動成為診治治療師
        for tid in b.get("therapist_ids") or []:
            t = self.svc.auth.get(int(tid))
            if t and t["role"] == "therapist" and t["org_id"] == org_id:
                self.svc.store.add_team(uid, t["id"])
        if acc:
            try:
                self.svc.auth.create(acc.get("username", ""), acc.get("password", ""), "patient", uid, b["name"].strip())
            except AuthError as e:
                self._audit("create_user", uid)
                return self._json({"id": uid, "account_error": str(e)})
        self._audit("create_user", uid)
        self._json({"id": uid})

    @route("GET", r"/api/users/(\d+)/summary")
    def user_summary(self, uid):
        uid = self._own(uid)
        if self.me["role"] == "therapist":
            self._audit("view_user", uid)
        out = self.svc.summary(uid)
        if self.me["role"] == "therapist":
            out["account"] = self.svc.auth.for_user(uid)
            out["team"] = self._team(uid)
            out["user"]["org_name"] = (self.svc.store.org(out["user"].get("org_id")) or {}).get("name")
        self._json(out)

    def _team(self, uid: int) -> list[dict]:
        out = []
        for aid in self.svc.store.team(uid):
            a = self.svc.auth.get(aid)
            if a:
                out.append({"id": a["id"], "name": a["display_name"], "username": a["username"], "active": bool(a["active"])})
        return out

    @route("GET", r"/api/users/(\d+)/team", THERAPIST)
    def team(self, uid):
        """診治治療師名單，以及可加入的同機構治療師。"""
        uid = self._own(uid)
        u = self.svc.store.user(uid)
        team = self._team(uid)
        ids = {t["id"] for t in team}
        cands = [{"id": a["id"], "name": a["display_name"], "username": a["username"]}
                 for a in self.svc.auth.list("therapist", u["org_id"])
                 if not a["is_admin"] and a["active"] and a["id"] not in ids]
        self._json({"team": team, "candidates": cands})

    @route("POST", r"/api/users/(\d+)/team", THERAPIST)
    def team_change(self, uid):
        uid = self._own(uid)
        b = self._body()
        aid = int(b.get("account_id") or 0)
        u = self.svc.store.user(uid)
        if b.get("action") == "remove":
            team = self.svc.store.team(uid)
            if aid in team and len(team) <= 1 and not self.me["is_admin"]:
                raise AuthError("每位長者至少要有一位診治治療師", 400)
            self.svc.store.remove_team(uid, aid)
            self._audit("team_remove", f"user{uid}-acct{aid}")
        else:
            t = self.svc.auth.get(aid)
            if not t or t["role"] != "therapist" or t["is_admin"] or t["org_id"] != u["org_id"]:
                raise AuthError("只能加入同機構的治療師", 400)
            self.svc.store.add_team(uid, aid)
            self._audit("team_add", f"user{uid}-acct{aid}")
        self._json({"ok": True})

    @route("GET", r"/api/users/(\d+)/sessions")
    def user_sessions(self, uid):
        uid = self._own(uid)
        q = self._q()
        days = float(q.get("days", 3650))
        self._json(self.svc.store.sessions(uid, time.time() - days * DAY, limit=int(q.get("limit", 2000))))

    @route("GET", r"/api/users/(\d+)/trend")
    def user_trend(self, uid):
        uid = self._own(uid)
        q = self._q()
        self._json(self.svc.trend(uid, q.get("metric", "sts5_time"), q.get("period", "week"),
                                  float(q.get("days", 365))))

    @route("GET", r"/api/users/(\d+)/notes", THERAPIST)
    def user_notes(self, uid):
        uid = self._own(uid)
        self._json(self.svc.store.notes(uid))

    @route("POST", r"/api/users/(\d+)/notes", THERAPIST)
    def add_note(self, uid):
        uid = self._own(uid)
        b = self._body()
        text = (b.get("text") or "").strip()
        if not text:
            raise ValueError("紀錄內容是空的")
        self.svc.store.add_note(uid, text, self.me["name"], b.get("session_id"))
        self._json({"ok": True})

    @route("POST", r"/api/users/(\d+)/reset_baseline", THERAPIST)
    def reset_baseline(self, uid):
        uid = self._own(uid)
        reason = (self._body().get("reason") or "").strip()
        if not reason:
            raise ValueError("請填寫重設原因（例如換電極位置、術後）")
        self.svc.store.reset_baseline(uid)
        self.svc.store.add_param_change(uid, self.me["name"], "anchor_reset", None, "重設", reason)
        self._audit("reset_baseline", f"user{uid}：{reason}")
        self._json({"ok": True})

    # ---- 步驟 20：初評／複評、個人參數、調參紀錄 ----
    LABELS = ("normal", "E1", "E2", "E3")

    @route("GET", r"/api/users/(\d+)/assessments", THERAPIST)
    def user_assessments(self, uid):
        uid = self._own(uid)
        st = self.svc.store
        pp = personal_params(self.svc.cfg, st.user_params(uid))
        self._json({"assessments": st.assessments(uid), "params": pp,
                    "param_spec": self.svc.cfg["personal_params"], "changes": st.param_changes(uid),
                    "review": self.svc.review_info(uid), "labels": self.svc.cfg["error_labels"],
                    "baseline_status": st.baseline_status(uid)})

    @route("POST", r"/api/users/(\d+)/assessments", THERAPIST)
    def add_assessment(self, uid):
        """B1 初評／E1 複評：標記 正常／E1／E2／E3＋碼錶 5 次起立＋握力。"""
        uid = self._own(uid)
        b = self._body()
        label = b.get("label")
        if label not in self.LABELS:
            raise ValueError("請選擇評估結果（正常／E1／E2／E3）")
        kind = "review" if self.svc.store.assessments(uid) else "initial"

        def opt(k, lo, hi):
            v = b.get(k)
            if v in (None, ""):
                return None
            v = float(v)
            if not lo <= v <= hi:
                raise ValueError(f"{k} 超出合理範圍 {lo}–{hi}")
            return v
        sw, grip = opt("sts5_stopwatch_s", 3, 120), opt("grip_kg", 0, 100)
        prev = self.svc.store.assessment_at(uid)
        aid = self.svc.store.add_assessment(uid, kind, label, self.me["name"], sw, grip, (b.get("note") or "").strip()[:500])
        if prev is None or prev["label"] != label:
            self.svc.store.add_param_change(uid, self.me["name"], "baseline_label", prev and prev["label"], label,
                                            (b.get("note") or "").strip() or ("初評" if kind == "initial" else "複評"))
        self._audit(f"assessment_{kind}", f"user{uid}={label}")
        self._json({"id": aid, "kind": kind})

    @route("POST", r"/api/users/(\d+)/params", THERAPIST)
    def set_params(self, uid):
        """E2：只能改 personal_params 列出的鍵，超出範圍拒絕；E4：原因必填，每項留紀錄。"""
        uid = self._own(uid)
        b = self._body()
        reason = (b.get("reason") or "").strip()
        if not reason:
            raise ValueError("請填寫調整原因")
        spec = self.svc.cfg["personal_params"]
        changes = b.get("params") or {}
        if not isinstance(changes, dict) or not changes:
            raise ValueError("沒有要調整的參數")
        bad = [k for k in changes if k not in spec]
        if bad:
            raise AuthError("這些參數屬於系統層，治療師不能調整：" + "、".join(map(str, bad)), 403)
        cur = self.svc.store.user_params(uid)
        new = dict(cur)
        for k, v in changes.items():
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{spec[k]['label']}：請輸入數字") from None
            if not math.isfinite(v) or not spec[k]["min"] <= v <= spec[k]["max"]:
                raise ValueError(f"{spec[k]['label']}：必須在 {spec[k]['min']}–{spec[k]['max']} 之間")
            new[k] = v
        old_pp = personal_params(self.svc.cfg, cur)
        self.svc.store.set_user_params(uid, new)
        for k in changes:
            if old_pp.get(k) != new[k]:
                self.svc.store.add_param_change(uid, self.me["name"], k, old_pp.get(k), new[k], reason)
                self._audit("param_change", f"user{uid} {k}: {old_pp.get(k)}→{new[k]}（{reason}）")
        self._json({"ok": True, "params": personal_params(self.svc.cfg, new)})

    @route("GET", r"/api/users/(\d+)/export\.csv", THERAPIST)
    def export(self, uid):
        uid = self._own(uid)
        self._audit("export_csv", uid)
        data = self.svc.export_csv(uid).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="user{uid}_sessions.csv"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    # ================================================================ 量測
    @route("POST", "/api/sessions/start")
    def session_start(self):
        b = self._body()
        uid = self.me["user_id"] if self.me["role"] == "patient" else int(b["user_id"])
        self._own(uid)
        self.svc.hub.start_session(b["device_id"], uid, b.get("mode", "sts5"), int(b.get("arm_support", 0)))
        self._json({"ok": True})

    @route("POST", "/api/sessions/stop")
    def session_stop(self):
        dev = str(self._body().get("device_id", ""))
        self._device_guard(dev)
        self.svc.hub.stop_session(dev)
        self._json({"ok": True})

    def _session(self, sid) -> dict:
        s = self.svc.store.session(int(sid))
        if not s:
            raise KeyError(sid)
        self._own(s["user_id"])
        return s

    @route("GET", r"/api/sessions/(\d+)")
    def session_detail(self, sid):
        s = self._session(sid)
        if self.me["role"] == "therapist":
            self._audit("view_session", sid)
        s["prev_id"], s["next_id"] = self.svc.store.neighbors(s["user_id"], s["started_at"])
        self._json(s)

    @route("POST", r"/api/sessions/(\d+)/label", THERAPIST)
    def session_label(self, sid):
        self._session(sid)
        labels = [l for l in self._body().get("labels", []) if l in CATALOG]
        self.svc.store.label_session(int(sid), labels, self.me["name"])
        self._json({"ok": True, "labels": labels})

    @route("POST", "/api/demo/simulate")
    def demo_simulate(self):
        if self.me["role"] == "patient":   # 長者／家屬帳號只收裝置實測資料
            raise AuthError("長者／家屬帳號不能使用模擬資料", 403)
        b = self._body()
        uid = int(b["user_id"])
        self._own(uid)
        sid = self.svc.simulate(uid, b.get("problems", []), float(b.get("severity", 0.7)))
        self.svc.hub.publish({"type": "session_done", "session_id": sid, "user_id": uid, "device": "SIM"})
        self._json({"session_id": sid})

    # ================================================================ AI 與資料庫維護（治療師）
    @route("GET", "/api/model", THERAPIST)
    def model_info(self):
        m = self.svc.analyzer.model
        self._json({"loaded": bool(m), "meta": m.meta if m else None, "ml_weight": self.svc.analyzer.ml_weight(),
                    "labels": m.labels if m else [], "features": m.features if m else [],
                    "train": self.svc.train_status})

    @route("POST", "/api/model/retrain", ADMIN)
    def model_retrain(self):
        self._json({"started": self.svc.retrain()})

    @route("GET", "/api/storage/stats", ADMIN)
    def storage_stats(self):
        self._json(self.svc.store.stats())

    @route("POST", "/api/storage/compact", ADMIN)
    def storage_compact(self):
        self._json(compact(self.svc.store, self.svc.cfg))


class QuietHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 上 SO_REUSEADDR 允許兩個程式同時佔用同一個埠：舊伺服器沒關時，新伺服器也能啟動，
    # 結果網頁有時由舊程式回應。關掉後，重複啟動會直接失敗並提示。
    allow_reuse_address = os.name != "nt"

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError, ssl.SSLError)):
            return   # 用戶端中斷連線（Windows 常見 WinError 10053），不是程式錯誤
        super().handle_error(request, client_address)


def serve(svc: Service, host: str, port: int, certfile: str | None = None, keyfile: str | None = None,
          hsts: bool = False) -> ThreadingHTTPServer:
    """certfile/keyfile 有提供時啟用 HTTPS。hsts：憑證屬於正式網域時才開。"""
    handler = type("BoundHandler", (Handler,), {"svc": svc, "secure": bool(certfile), "hsts": hsts})
    httpd = QuietHTTPServer((host, port), handler)
    if certfile:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile, keyfile)
        # 握手留到各連線自己的執行緒做；否則一個連上卻不說話的用戶端就會卡住整個伺服器
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)
    return httpd
