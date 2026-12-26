# 05 GitHub 協作

本專案的 GitHub repo：[`Okamiamaya/Leg-Guardian-System`](https://github.com/Okamiamaya/Leg-Guardian-System)（開源，MIT 授權）。

## 想貢獻程式？
1. Fork 本 repo，建立分支（例如 `fix/onset-threshold`）
2. 修改後先跑測試：`cd server && python -m unittest discover -s tests -t .`
3. 發 Pull Request，說明改了什麼、為什麼；動到判讀門檻請附上資料來源或標【估計】
4. 回報問題請開 Issue，附上版本號（App 右下角或 `server/lg/__init__.py`）與重現步驟；**不要附上任何真人量測資料**

## 維護者用：GitHub Desktop
1. 用 GitHub Desktop 加入本機資料夾
2. 有修改時，左側會列出變更的檔案；下方填寫說明 → **Commit to main** → **Push origin**

## 維護者用：同步腳本
- 第一次在新電腦設定：雙擊 `scripts/GitHub初次設定.bat`
- 之後提交並上傳：`python scripts/git_sync.py push`
- 腳本上傳前會檢查不含資料庫、密碼與 Wi-Fi 帳密

## 不會被上傳的檔案
`.gitignore` 已排除：資料庫（`*.sqlite3`）、首次登入密碼、`settings.json`、`secrets.h`、裝置金鑰、憑證與私鑰、CSV 匯出，
以及競賽影片、簡報 PDF 與照片等素材。


---
[← 回到 README](../README.md)
