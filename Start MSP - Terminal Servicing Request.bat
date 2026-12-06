@echo off
setlocal
cd /d "%~dp0"
title MSP - Terminal Servicing Request

set "PY="
where python >nul 2>nul
if not errorlevel 1 set "PY=python"

if not defined PY (
  where py >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)

if not defined PY (
  echo.
  echo Python 3 was not found on this computer.
  echo.
  echo Install Python from https://www.python.org/downloads/
  echo or open index.html directly in your browser instead.
  echo.
  pause
  exit /b 1
)

%PY% server.py
if errorlevel 1 (
  echo.
  echo The app stopped unexpectedly. See the message above.
  pause
)
