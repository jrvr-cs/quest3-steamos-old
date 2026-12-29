@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (py -3 tools\get_steamos.py) else (python tools\get_steamos.py)
pause
