@echo off
rem 一鍵啟動腿力守護者本地端（第一次會自動安裝 numpy、scipy）
cd /d "%~dp0server"
call start_server.bat %*
