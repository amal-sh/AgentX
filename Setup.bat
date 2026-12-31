@echo off
cd /d "%~dp0"
echo Setting up Agent X Open. This needs Python 3.11 or newer and the internet, once.
set "PY="
for %%V in (3.12 3.13 3.11 3.14) do if not defined PY py -%%V -c "import tkinter" >nul 2>&1 && set "PY=py -%%V"
if not defined PY python -c "import sys, tkinter; sys.exit(sys.version_info < (3, 11))" >nul 2>&1 && set "PY=python"
if not defined PY (
  echo.
  echo Python wasn't found. Install Python 3.12 from https://www.python.org/downloads/ and run this again.
  if not defined QUIET pause
  exit /b 1
)
%PY% -m venv .venv || goto :failed
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto :failed
echo.
echo Done. Start it with "Agent X Open.bat".
if not defined QUIET pause
exit /b 0
:failed
echo.
echo The setup didn't finish. Check the internet connection and run this again.
if not defined QUIET pause
exit /b 1
