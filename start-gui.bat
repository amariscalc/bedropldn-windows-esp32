@echo off
setlocal
cd /d "%~dp0host"
rem Prefer a new Python via the py launcher; this tool needs Python 3.12+.
set "PY="
call :try "py -3.13"
if not defined PY call :try "py -3.12"
if not defined PY call :try "py -3"
if not defined PY call :try "python"
if not defined PY call :try "python3"
if not defined PY (
  echo.
  echo Python 3.12 or newer was not found on this PC.
  echo This tool needs Python 3.12+ ^(the ldn package requires it^).
  echo.
  echo Please install Python 3.12 or newer from:
  echo   https://www.python.org/downloads/
  echo During install, check "Add python.exe to PATH".
  echo Then run start-gui.bat again.
  echo.
  pause
  exit /b 1
)
for /f "delims=" %%V in ('%PY% -c "import sys; print(sys.version.split()[0])"') do set "PYVER=%%V"
echo Using Python %PYVER% ^(%PY%^)
%PY% -c "import serial, importlib.util, sys; sys.exit(0 if importlib.util.find_spec('ldn') and importlib.util.find_spec('esptool') else 1)" >nul 2>nul
if errorlevel 1 (
  echo Installing pyserial, ldn and esptool...
  %PY% -m pip install pyserial ldn esptool
  if errorlevel 1 (
    echo Install failed. Check the messages above.
    pause
    exit /b 1
  )
)
%PY% -m bedrop_host.gui
if errorlevel 1 pause
endlocal
exit /b 0

:try
rem %~1 = candidate command; accept it only if it runs Python 3.12+.
%~1 -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=%~1"
exit /b 0
