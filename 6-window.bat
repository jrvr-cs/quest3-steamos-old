@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (py -3 tools\window.py) else (python tools\window.py)
pause
