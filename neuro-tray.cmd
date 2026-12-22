@echo off
rem Neuro in the notification area, for a PC where double-clicking neuro_tray.pyw does not work.
cd /d "%~dp0"
start "" pythonw neuro_tray.pyw
