@echo off
rem Double-click to start Neuro: the terminal chat, with the companion service and Discord bot behind it.
rem Ctrl+Q in the chat closes all three. Logs: logs\service.log and logs\discord_bot.log
setlocal
cd /d "%~dp0"
if defined WT_SESSION goto run
where wt >nul 2>nul || goto run
start "" wt -d "%CD%" --title Neuro cmd /c "%~f0"
exit /b
:run
python launcher.py
if errorlevel 1 pause
