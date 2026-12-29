@echo off
setlocal DisableDelayedExpansion
python -B "%~dp0launch.py" --pick
if errorlevel 1 pause
