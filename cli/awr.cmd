@echo off
setlocal DisableDelayedExpansion
rem Typed in a project folder. Left to itself cmd.exe looks for python in that folder before PATH.
set "NoDefaultCurrentDirectoryInExePath=1"
python -B "%~dp0..\launch.py" %*
exit /b %errorlevel%
