@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (py -3 tools\firmware.py) else (python tools\firmware.py)
pause
