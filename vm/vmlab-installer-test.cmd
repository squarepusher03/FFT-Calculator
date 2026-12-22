@echo off
rem vmlab-installer-test for cmd and PowerShell: vm\vmlab-installer-test <inventory|clean|run|suite|clone|unclone> <profile> [...]
rem The installer against APP_OUTLINE.md, in a vmlab Windows VM (vm\installer_test.py says more). Another venv: set VENV=D:\x\.venv first.
setlocal
if "%VENV%"=="" set "VENV=%~dp0..\..\.venv"
if not exist "%VENV%\Scripts\python.exe" (
  echo No Python at %VENV%\Scripts\python.exe - point VENV at the venv first, e.g.  set VENV=C:\path\to\.venv
  exit /b 1
)
"%VENV%\Scripts\python.exe" -u -I -X utf8 "%~dp0installer_test.py" %*
exit /b %ERRORLEVEL%
