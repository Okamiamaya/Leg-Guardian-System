@echo off
rem 忘記系統管理者（admin）密碼時使用：產生一組新密碼（原密碼無法還原）
cd /d "%~dp0server"
python tools\reset_admin.py %*
pause
