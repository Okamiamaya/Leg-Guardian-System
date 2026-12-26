@echo off
rem 在新電腦第一次設定 GitHub（之後用根目錄的「同步到GitHub.bat」）
cd /d "%~dp0.."
python scripts\git_sync.py setup
pause
