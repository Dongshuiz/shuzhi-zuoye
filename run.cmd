@echo off
chcp 65001 >nul
setlocal
set "PY="
for /f "delims=" %%i in ('where python 2^>nul') do if not defined PY set "PY=%%i"
if not defined PY set "PY=%USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
if not exist "%PY%" (
  echo [ShotCall] Python not found.
  echo Install Python 3.10+ or DSH Desktop, then run this file again.
  pause
  exit /b 1
)
cd /d "%~dp0"
if "%~1"=="" (
  start "" "%PY%" -m shotcall.desktop
  exit /b 0
)
if "%1"=="demo" (
  "%PY%" -m shotcall demo
  echo.
  pause
  exit /b 0
)
if "%1"=="web" (
  "%PY%" -m shotcall.webapp
  exit /b 0
)
"%PY%" -m shotcall %*