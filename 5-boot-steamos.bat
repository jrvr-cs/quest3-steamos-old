@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (py -3 tools\boot.py steamos %*) else (python tools\boot.py steamos %*)
pause
