@echo off
rem Double-click to start TradeBot and open it in your browser.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
if errorlevel 1 pause
