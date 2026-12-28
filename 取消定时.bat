@echo off
rem Cancel any pending shutdown scheduled by Windows
shutdown /a
if errorlevel 1 (
  echo No pending shutdown task was found.
) else (
  echo Pending shutdown task cancelled.
)
timeout /t 2 >nul
