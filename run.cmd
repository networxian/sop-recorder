@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\.ready" (
  echo Setting up SOP Recorder - first run only, takes about a minute...
  if not exist ".venv\Scripts\python.exe" (
    py -3 -m venv .venv 2>nul || python -m venv .venv || goto :nopython
  )
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto :failed
  echo ok> ".venv\.ready"
)
start "" ".venv\Scripts\pythonw.exe" -m sop_recorder
exit /b 0

:nopython
echo Python 3.10 or newer is required: https://www.python.org/downloads/windows/
pause
exit /b 1

:failed
echo Installing dependencies failed. See the messages above.
pause
exit /b 1
