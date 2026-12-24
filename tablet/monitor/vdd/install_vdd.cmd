@echo off
rem Parsec VDD silent installer wrapper for NEXUS second-screen (see install_vdd.ps1).
rem Run from an elevated shell, or let install_vdd.ps1 relaunch itself elevated (UAC).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_vdd.ps1" %*
exit /b %ERRORLEVEL%
