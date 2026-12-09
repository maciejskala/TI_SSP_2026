@echo off
rem Guided demonstration of the traffic generator (README, Section 7.1).
rem Double-click this file, or run it from a terminal; arguments are passed on
rem to traffic\demo.py (try --help). Mininet runs in WSL, figures are drawn by
rem the Python of Windows, which needs matplotlib (pip install matplotlib).
setlocal
cd /d "%~dp0"

set "PY="
where python >nul 2>nul && set "PY=python"
if not defined PY where py >nul 2>nul && set "PY=py -3"
if not defined PY (
    echo Python 3 was not found on this machine.
    echo Install it from python.org, then run: pip install matplotlib
    pause
    exit /b 1
)

%PY% traffic\demo.py %*
set "CODE=%errorlevel%"
rem 0: all steps done, 3: a step failed and demo.py has said so. Anything else
rem is a crash: keep the window open so that the message can be read.
if not "%CODE%"=="0" if not "%CODE%"=="3" if "%~1"=="" pause
exit /b %CODE%
