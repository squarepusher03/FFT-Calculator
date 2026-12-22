@echo off
rem vmlab: run by autounattend.xml's FirstLogonCommands from the seed CD. Copies the provisioning files to C:\vmlab
rem (the CD's letter changes later) and starts phase 1 of provision.ps1.
set SEED=%~d0
if not exist C:\vmlab mkdir C:\vmlab
copy /y "%SEED%\provision.ps1" C:\vmlab\ >nul
copy /y "%SEED%\vmlab-config.ps1" C:\vmlab\ >nul
if exist "%SEED%\*.msu" copy /y "%SEED%\*.msu" C:\vmlab\ >nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\vmlab\provision.ps1 -Phase 1 >> C:\vmlab\provision-phase1.txt 2>&1
