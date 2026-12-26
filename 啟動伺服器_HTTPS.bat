@echo off
rem 一鍵啟動（加密連線 HTTPS）：第一次會自動安裝 cryptography 並產生本機憑證
cd /d "%~dp0server"
python -m pip install -r requirements-https.txt
call start_server.bat --https %*
