@echo off
setlocal DisableDelayedExpansion
rem Typed in a project folder. Left to itself cmd.exe looks for python in that folder before PATH.
set "NoDefaultCurrentDirectoryInExePath=1"
rem The last line: what Python ends with is what this file ends with. It is not read back through
rem %errorlevel%, which a variable of that name in the environment would stand in for.
python -B "%~dp0..\launch.py" %*
