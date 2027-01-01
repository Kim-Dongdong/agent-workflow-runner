@echo off
setlocal DisableDelayedExpansion
rem Typed in a project folder. Left to itself cmd.exe looks for python in that folder before PATH.
rem The second name tells launch.py that this file set the first, so that neither is passed on.
if not defined NoDefaultCurrentDirectoryInExePath (
    set "NoDefaultCurrentDirectoryInExePath=1"
    set "AWR_CLI_EXE_RULE=1"
)
python -B "%~dp0..\launch.py" %*
exit /b %errorlevel%
