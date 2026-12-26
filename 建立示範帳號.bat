@echo off
rem 建立示範機構、示範治療師（demo_pt／demo_pt2／demo_pt3）與示範長者（不會刪除既有資料）
cd /d "%~dp0server"
python tools\seed_demo.py
pause
