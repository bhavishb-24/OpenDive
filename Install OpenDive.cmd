@echo off
rem Double-click to install OpenDive (or to update it). Runs install.ps1 from this folder.
if not exist "%~dp0install.ps1" (
  echo Please unzip the download first: right-click the zip file, choose "Extract All", then open the new folder.
  pause
  exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
if errorlevel 1 pause
