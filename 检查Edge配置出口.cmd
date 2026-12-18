@echo off
setlocal
call "%~dp0vps.cmd" edge-check %*
set "CHECK_RESULT=%ERRORLEVEL%"
if not "%CHECK_RESULT%"=="0" pause
exit /b %CHECK_RESULT%
