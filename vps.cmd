@echo off
setlocal
chcp 65001 >nul
python -B -X utf8 "%~dp0vps.py" %*
exit /b %errorlevel%
