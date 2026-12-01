@echo off
cd /d "%~dp0"
uv run kap-indir-gui
if errorlevel 1 pause
