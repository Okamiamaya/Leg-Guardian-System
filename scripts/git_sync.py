"""把專案上傳到 GitHub（給「GitHub初次設定.bat」「同步到GitHub.bat」呼叫）。

  python scripts/git_sync.py setup   第一次：建立版本庫、設定遠端、第一次上傳
  python scripts/git_sync.py push    之後：提交所有修改並上傳

安全檢查：資料庫、首次登入密碼、Wi-Fi 帳密（secrets.h）、裝置金鑰、憑證與私鑰一律不上傳。
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = "https://github.com/Okamiamaya/Leg-Guardian-System.git"
MSG_FILE = ROOT / ".claude_commit_msg.txt"
FORBIDDEN = re.compile(r"(\.sqlite3|FIRST_LOGIN|secrets\.h$|device_key\.(h|txt)$|/tls/|settings\.json$|\.pem$|\.csv$)", re.I)


def git(*args, check=True, capture=False):
    r = subprocess.run(["git", *args], cwd=ROOT, text=True, encoding="utf-8", errors="replace",
                       capture_output=capture)
    if check and r.returncode != 0:
        raise SystemExit(f"\n[錯誤] git {' '.join(args)} 失敗。請把上面的訊息截圖給 Claude。")
    return r


def out(*args) -> str:
    return git(*args, check=False, capture=True).stdout.strip()


def staged_safety():
    bad = [f for f in out("diff", "--cached", "--name-only").splitlines() if FORBIDDEN.search(f)]
    if bad:
        git("reset", "-q")
        raise SystemExit("[錯誤] 下列檔案含個資或密碼，已停止上傳：\n  " + "\n  ".join(bad) +
                         "\n請通知 Claude 檢查 .gitignore。")


def commit(default_msg: str | None = None):
    git("add", "-A")
    staged_safety()
    if git("diff", "--cached", "--quiet", check=False).returncode == 0:
        print("沒有新的修改需要提交。")
        return
    if MSG_FILE.exists():
        print("使用 Claude 寫好的修改說明：\n" + MSG_FILE.read_text(encoding="utf-8"))
        git("commit", "-q", "-F", str(MSG_FILE))
    else:
        msg = default_msg or input("這次修改的說明（可直接按 Enter）：").strip() or "更新"
        git("commit", "-q", "-m", msg)


def setup():
    if not (ROOT / ".gitignore").exists():
        raise SystemExit("[錯誤] 缺少 .gitignore，為了保護病患資料，停止。")
    repo = input(f"請貼上 GitHub repo 網址（直接按 Enter 使用 {DEFAULT_REPO}）：").strip() or DEFAULT_REPO
    if not (ROOT / ".git").exists():
        git("init", "-q")
        git("checkout", "-q", "-b", "main", check=False)
    git("config", "core.quotepath", "false")
    if not out("config", "user.name"):
        git("config", "user.name", "Okamiamaya")
        git("config", "user.email", "Okamiamaya@users.noreply.github.com")
    git("remote", "remove", "origin", check=False, capture=True)
    git("remote", "add", "origin", repo)
    commit("腿力守護者：初始版本（韌體、本地端、App）")
    git("branch", "-M", "main")
    print("連線到 GitHub（第一次會跳出瀏覽器，請登入 GitHub 並授權）…")
    git("fetch", "origin", check=False)
    if git("rev-parse", "--verify", "-q", "origin/main", check=False, capture=True).returncode == 0:
        print("GitHub 上已經有內容，先合併（有衝突時以這台電腦的版本為準）…")
        git("merge", "origin/main", "--allow-unrelated-histories", "--no-edit", "-X", "ours")
    git("push", "-u", "origin", "main")
    print("\n==== 完成！之後要上傳修改，雙擊「同步到GitHub.bat」即可 ====")


def push():
    if not (ROOT / ".git").exists():
        raise SystemExit("還沒設定過 GitHub，請先雙擊 scripts 資料夾裡的「GitHub初次設定.bat」。")
    commit()
    git("pull", "--rebase", "-q", "origin", "main")
    git("push", "origin", "main")
    if MSG_FILE.exists():
        MSG_FILE.unlink()
    print("==== 已同步到 GitHub ====")
    print(out("log", "-1", "--oneline"))


if __name__ == "__main__":
    if not shutil.which("git"):
        raise SystemExit("[錯誤] 這台電腦還沒安裝 Git，請先安裝 Git for Windows：https://git-scm.com/download/win"
                         "（全部用預設選項），裝好後再試一次。")
    {"setup": setup, "push": push}.get(sys.argv[1] if len(sys.argv) > 1 else "push", push)()
