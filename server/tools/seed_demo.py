"""建立示範資料：3 位虛擬長者、約 6 個月的每日檢測紀錄（全部為【模擬】資料）。

  王奶奶：前 4 個月穩定，最近 6 週慢慢變慢、大腿前側出力下降（示範「連續兩週變差 → 紅燈」）
  陳爺爺：一直穩定
  林奶奶：一開始「太晚用力（借力）」，第 3 個月開始練習後逐漸改善

用法： python tools/seed_demo.py   或   python run.py --demo
"""
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lg import synthetic as S  # noqa: E402

DAY = 86400.0
DEMO_USERS = [
    ("王奶奶（示範）", 1945, "F", "decline", "wang"),
    ("陳爺爺（示範）", 1942, "M", "stable", "chen"),
    ("林奶奶（示範）", 1948, "F", "improve", "lin"),
]
DEMO_PW = "demo1234"                       # 示範治療師密碼
DEMO_PATIENT_PW = "123456"                 # 示範長者密碼（wang／chen／lin）
DEMO_ORG, DEMO_ORG2 = "示範復健診所", "示範長照中心"
# 治療師帳號、顯示名稱、機構、負責的長者
DEMO_THERAPISTS = [
    ("demo_pt", "示範治療師甲", DEMO_ORG, ["王奶奶（示範）", "陳爺爺（示範）"]),
    ("demo_pt2", "示範治療師乙", DEMO_ORG, ["林奶奶（示範）"]),
    ("demo_pt3", "長照中心治療師", DEMO_ORG2, []),
]


def demo_org_id(svc, name: str) -> int:
    for o in svc.store.orgs():
        if o["name"] == name:
            return o["id"]
    return svc.store.add_org(name)


def ensure_demo_accounts(svc, log=print):
    """示範機構、治療師、長者帳號與診治關係（已存在就跳過）。正式使用請停用這些帳號。"""
    from lg.auth import AuthError
    by_name = {u["name"]: u for u in svc.store.users()}
    demo_names = [u[0] for u in DEMO_USERS]
    # 示範長者已經存在（例如舊版升級後放在「預設機構」）時，示範治療師加入同一個機構
    existing_org = next((by_name[n]["org_id"] for n in demo_names if n in by_name), None)
    for username, display, org_name, patients in DEMO_THERAPISTS:
        oid = existing_org if (org_name == DEMO_ORG and existing_org) else demo_org_id(svc, org_name)
        try:
            aid = svc.auth.create(username, DEMO_PW, "therapist", display_name=display, org_id=oid)
        except AuthError:
            aid = svc.auth.db.execute("SELECT id FROM accounts WHERE username=?", (username,)).fetchone()[0]
        # 示範治療師的診治名單照上面的設定（只動示範帳號與示範長者）
        for pname in demo_names:
            if pname in by_name:
                if pname in patients:
                    svc.store.add_team(by_name[pname]["id"], aid)
                else:
                    svc.store.remove_team(by_name[pname]["id"], aid)
    for name, *_, acc in DEMO_USERS:
        if name in by_name and not svc.auth.for_user(by_name[name]["id"]):
            try:
                svc.auth.create(acc, DEMO_PATIENT_PW, "patient", by_name[name]["id"], name)
            except AuthError:
                pass
    log(f"  示範帳號｜治療師：demo_pt（王、陳）、demo_pt2（林）、demo_pt3（另一機構）密碼 {DEMO_PW}"
        f"｜長者：wang、chen、lin 密碼 {DEMO_PATIENT_PW}")


# 步驟 20 B1：示範初評標籤（王、陳：正常；林：E3 前側太晚用力）與碼錶、握力
DEMO_LABEL = {"decline": "normal", "stable": "normal", "improve": "E3"}
DEMO_STOPWATCH = {"decline": 10.8, "stable": 11.5, "improve": 13.2}
DEMO_GRIP = {"decline": 19.5, "stable": 28.0, "improve": 17.0}


def plan(kind: str, day: int, total: int, rng):
    """回傳（問題集合, 嚴重度）。"""
    if kind == "decline":
        left = total - day
        if left < 42:
            sev = 0.3 + 0.7 * (42 - left) / 42
            probs = {"SLOW_STS"} if left > 28 else {"SLOW_STS", "QUAD_UNDERUSE"}
            if rng.random() < 0.3:
                probs.add("FATIGUE")
            return probs, sev
        return (set(), 0.0) if rng.random() > 0.05 else ({"JERKY"}, 0.4)
    if kind == "improve":
        if day < 60:
            return {"LATE_QUAD_ONSET"}, 0.9
        sev = max(0.0, 0.9 - (day - 60) / 70)
        return ({"LATE_QUAD_ONSET"}, sev) if sev > 0.15 else (set(), 0.0)
    return (set(), 0.0) if rng.random() > 0.04 else ({"COCONTRACTION"}, 0.5)


def seed(svc, days: int = 180, per_week: int = 5, log=print):
    existing = {u["name"] for u in svc.store.users()}
    now = time.time()
    for name, by, sex, kind, _acc in DEMO_USERS:
        if name in existing:
            continue
        uid = svc.store.add_user(name, by, sex, "single_leg", "家屬：示範", "示範資料（模擬）",
                                 org_id=demo_org_id(svc, DEMO_ORG))
        rng = np.random.default_rng(uid * 7)
        person = S.Person.random(np.random.default_rng(uid * 13))
        n = 0
        t_start = now - days * DAY
        label = DEMO_LABEL[kind]
        for d in range(days):
            # 步驟 20：熟悉期結束（第 8 天）治療師初評；之後每 28 天複評（第 5、9… 週），最近一次故意留著「複評到期」
            if d == 7:
                svc.store.add_assessment(uid, "initial", label, "示範治療師甲", sts5_stopwatch_s=DEMO_STOPWATCH[kind],
                                         grip_kg=DEMO_GRIP[kind], note="示範：熟悉期結束初評", t=t_start + d * DAY + 15 * 3600)
                svc.store.add_param_change(uid, "示範治療師甲", "baseline_label", None, label, "初評", t=t_start + d * DAY + 15 * 3600)
            k = d // 28
            if d % 28 == 1 and 1 <= k <= days // 28 - (0 if kind == "stable" else 1):
                svc.store.add_assessment(uid, "review", label, "示範治療師甲", note=f"示範：第 {4 * k + 1} 週複評，維持",
                                         t=t_start + d * DAY + 15 * 3600)
            if kind == "improve" and d == 90:     # 示範一次個人參數調整（E4、E5）
                t_ch = t_start + d * DAY + 14 * 3600
                svc.store.set_user_params(uid, {"z_threshold": 2.5})
                svc.store.add_param_change(uid, "示範治療師乙", "z_threshold", 2.0, 2.5,
                                           "示範：練習期間每日起伏較大，降低靈敏度避免誤報", t=t_ch)
            if rng.random() > per_week / 7:
                continue
            probs, sev = plan(kind, d, days, rng)
            t = t_start + d * DAY + rng.uniform(8, 11) * 3600
            keep_raw = d > days - 30            # 舊資料直接當作已壓縮，節省示範時間
            svc.simulate(uid, probs, sev, t=t, seed=int(rng.integers(1 << 30)), person=person, keep_raw=keep_raw)
            n += 1
        log(f"  建立 {name}：{n} 筆量測")
    ensure_demo_accounts(svc, log)


if __name__ == "__main__":
    from lg.api import Service
    seed(Service())
