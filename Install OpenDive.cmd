@echo off
rem Double-click to install OpenDive (or to update it). Runs install.ps1 from this folder.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
if errorlevel 1 pause
