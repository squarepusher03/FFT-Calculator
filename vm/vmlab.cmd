@echo off
rem vmlab (FFTCalculator's test VMs) for cmd and PowerShell: vm\vmlab <command> ...   (vm\vmlab.py says what each does)
rem Another venv: set VENV=D:\x\.venv first.
setlocal
if "%VENV%"=="" set "VENV=%~dp0..\..\.venv"
if not exist "%VENV%\Scripts\python.exe" (
  echo No Python at %VENV%\Scripts\python.exe - point VENV at the venv first, e.g.  set VENV=C:\path\to\.venv
  exit /b 1
)
"%VENV%\Scripts\python.exe" -I -X utf8 "%~dp0vmlab.py" %*
exit /b %ERRORLEVEL%
