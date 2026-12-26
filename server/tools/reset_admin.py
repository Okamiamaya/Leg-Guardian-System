"""忘記系統管理者密碼時使用：在這台電腦上直接重設（需要能存取伺服器資料夾的人才能執行）。

密碼在資料庫裡只存「雜湊值」，原本的密碼無法還原，只能重設成新密碼。

用法：
  python tools/reset_admin.py            重設 admin（或第一個系統管理者）
  python tools/reset_admin.py 帳號名稱    重設指定的帳號
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lg.auth import Auth, random_password  # noqa: E402
from lg.config import DATA_DIR, SETTINGS  # noqa: E402
from lg.storage import Store  # noqa: E402


def reset(db_path: Path, username: str | None = None) -> tuple[str, str]:
    store = Store(db_path)
    auth = Auth(store)
    with store.lock:
        if username:
            row = store.db.execute("SELECT id, username FROM accounts WHERE username=?", (username,)).fetchone()
        else:
            row = store.db.execute(
                "SELECT id, username FROM accounts WHERE is_admin=1 ORDER BY (username='admin') DESC, id LIMIT 1").fetchone()
    if row is None:
        raise SystemExit(f"[錯誤] 找不到帳號 {username or '（系統管理者）'}。")
    pw = random_password()
    auth.set_password(row["id"], pw, must_change=True)      # 同時解除鎖定、登出所有裝置
    with store.lock:
        store.db.execute("UPDATE accounts SET active=1 WHERE id=?", (row["id"],))
        store.db.commit()
    auth.audit(row["username"], "reset_password_local", "tools/reset_admin.py")
    (db_path.parent / "FIRST_LOGIN.txt").write_text(
        f"腿力守護者 重設後的登入資料（治療師入口）\n帳號：{row['username']}\n密碼：{pw}\n"
        "登入後系統會要求立刻改密碼；改完這個檔案會自動刪除。\n", encoding="utf-8")
    return row["username"], pw


if __name__ == "__main__":
    user, pw = reset(DATA_DIR / SETTINGS["storage"]["db_file"], sys.argv[1] if len(sys.argv) > 1 else None)
    print("\n==== 密碼已重設 ====")
    print(f"  帳號：{user}")
    print(f"  新密碼：{pw}")
    print("  請從「治療師登入」登入，系統會要求立刻改成你自己的密碼。")
    print("  （這組密碼也存在 server/data/FIRST_LOGIN.txt，改密碼後會自動刪除）\n")
