@echo off
chcp 65001 >nul
rem Double-click to start backend + frontend in one window.
rem Ctrl+C stops both.
cd /d "%~dp0.."
node scripts\dev.mjs
if errorlevel 1 pause
