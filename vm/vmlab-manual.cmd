@echo off
rem vmlab-manual (the VM for use by hand) for cmd and PowerShell: vm\vmlab-manual <command> ...   (vm\manual.py says
rem what each does). With no command it opens the VM: the same as  vmlab-manual open. The shortcuts
rem (vmlab-manual shortcuts) start this file; their window closes by itself once the VM is open, and stays open
rem on an error so it can be read.
rem Another venv: set VENV=D:\x\.venv first.
setlocal
set "WINDOW=" & echo %CMDCMDLINE% | find /i "/c" >nul && set "WINDOW=1"
if "%VENV%"=="" set "VENV=%~dp0..\..\.venv"
if not exist "%VENV%\Scripts\python.exe" (
  echo No Python at %VENV%\Scripts\python.exe - point VENV at the venv first, e.g.  set VENV=C:\path\to\.venv
  if defined WINDOW pause
  exit /b 1
)
if "%~1"=="" (
  "%VENV%\Scripts\python.exe" -I -X utf8 "%~dp0manual.py" open
) else (
  "%VENV%\Scripts\python.exe" -I -X utf8 "%~dp0manual.py" %*
)
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" if defined WINDOW pause
exit /b %RC%
