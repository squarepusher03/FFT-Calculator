@echo off
rem FFTCalculator installer tasks for cmd and PowerShell, no make needed (the Makefile does the same in WSL):
rem   make installer ^| make install ^| make uninstall ^| make check ^| make clean     (PowerShell: .\make ...)
rem Another venv: set VENV=D:\x\.venv first.
setlocal
if "%VENV%"=="" set "VENV=%~dp0..\.venv"
if not exist "%VENV%\Scripts\python.exe" (
  echo No Python at %VENV%\Scripts\python.exe - point VENV at the venv first, e.g.  set VENV=C:\path\to\.venv
  exit /b 1
)
pushd "%~dp0"
"%VENV%\Scripts\python.exe" -I -X utf8 "installer\make.py" %*
set RC=%ERRORLEVEL%
popd
exit /b %RC%
