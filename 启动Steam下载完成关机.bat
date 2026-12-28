@echo off
rem Launch Steam auto-shutdown watcher without a console window
where pyw >nul 2>nul
if errorlevel 1 goto nopython
start "" pyw -3 "%~dp0steam_auto_shutdown.py"
exit /b 0

:nopython
echo [ERROR] Python launcher "pyw" not found.
echo Please install Python 3 from python.org and tick "Add python.exe to PATH".
pause
exit /b 1
