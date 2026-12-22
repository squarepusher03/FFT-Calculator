@echo off
rem vmlab-dryrun for cmd and PowerShell: vm\vmlab-dryrun <profile> [--day YYYY-MM-DD ...] [--no-reset] [--keep]
rem Install, FFT work and uninstall in a vmlab Windows VM (vm\dryrun.py says more). Another venv: set VENV=D:\x\.venv first.
setlocal
if "%VENV%"=="" set "VENV=%~dp0..\..\.venv"
if not exist "%VENV%\Scripts\python.exe" (
  echo No Python at %VENV%\Scripts\python.exe - point VENV at the venv first, e.g.  set VENV=C:\path\to\.venv
  exit /b 1
)
"%VENV%\Scripts\python.exe" -I -X utf8 "%~dp0dryrun.py" %*
exit /b %ERRORLEVEL%
