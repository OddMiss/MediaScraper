@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
set /a restart_count=0

:run
echo Starting Telegram media bot...
echo.
python bot.py
set "bot_exit=%ERRORLEVEL%"
echo.
if "%bot_exit%"=="0" goto stopped
if "%bot_exit%"=="3" goto stopped

set /a restart_count+=1
set /a restart_delay=restart_count*5
if !restart_delay! GTR 60 set /a restart_delay=60
echo Bot exited unexpectedly (code %bot_exit%). Restarting in !restart_delay! seconds to resume unfinished downloads...
timeout /t !restart_delay! /nobreak >nul
goto run

:stopped
echo The bot stopped (code %bot_exit%).
pause
