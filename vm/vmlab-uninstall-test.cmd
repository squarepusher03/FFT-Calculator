@echo off
rem vmlab-uninstall-test for cmd and PowerShell: vm\vmlab-uninstall-test <profile> [--setup <exe>] [--keep]
rem Every uninstall path a user can take, in a vmlab Windows VM (vm\uninstall_test.py says more). Another venv: set VENV=D:\x\.venv first.
setlocal
if "%VENV%"=="" set "VENV=%~dp0..\..\.venv"
if not exist "%VENV%\Scripts\python.exe" (
  echo No Python at %VENV%\Scripts\python.exe - point VENV at the venv first, e.g.  set VENV=C:\path\to\.venv
  exit /b 1
)
"%VENV%\Scripts\python.exe" -I -X utf8 "%~dp0uninstall_test.py" %*
exit /b %ERRORLEVEL%
