@echo off
setlocal
rem Build the distributed Windows exe (onedir) with PyInstaller.
rem End users need no Python; building needs Python 3.12+.
rem Output: dist\bedrop-ldn-host\bedrop-ldn-host.exe
rem         dist\bedrop-ldn-host-windows.zip
cd /d "%~dp0.."

set "PY="
call :try "py -3.13"
if not defined PY call :try "py -3.12"
if not defined PY call :try "py -3"
if not defined PY call :try "python"
if not defined PY (
  echo Python 3.12 or newer was not found.
  echo Install it from https://www.python.org/downloads/
  echo ^(check "Add python.exe to PATH"^), then run this again.
  pause
  exit /b 1
)
for /f "delims=" %%V in ('%PY% -c "import sys; print(sys.version.split()[0])"') do set "PYVER=%%V"
echo Building with Python %PYVER% ^(%PY%^)

if not exist ".venv-build\Scripts\python.exe" (
  %PY% -m venv .venv-build
  if errorlevel 1 goto :fail
)
set "VPY=.venv-build\Scripts\python.exe"
%VPY% -m pip install --upgrade pip
if errorlevel 1 goto :fail
%VPY% -m pip install -r packaging\requirements-build.txt
if errorlevel 1 goto :fail

%VPY% -m PyInstaller packaging\bedrop-ldn-host.spec --noconfirm
if errorlevel 1 goto :fail

rem Firmware images also sit next to the exe (visible / writable);
rem the GUI searches there first, then inside the bundle.
if exist "firmware\bin\*.bin" (
  if not exist "dist\bedrop-ldn-host\firmware\bin" mkdir "dist\bedrop-ldn-host\firmware\bin"
  copy /y "firmware\bin\*.bin" "dist\bedrop-ldn-host\firmware\bin\" >nul
  copy /y "firmware\bin\README.md" "dist\bedrop-ldn-host\firmware\bin\" >nul
) else (
  echo.
  echo WARNING: no firmware binary in firmware\bin\ yet.
  echo The exe will build, but the flash button needs a binary:
  echo build the firmware with ESP-IDF v6.1.x first, or save one
  echo from an already-flashed board in the GUI. See
  echo firmware\bin\README.md. CI builds it automatically.
  echo.
)
copy /y "README.md" "dist\bedrop-ldn-host\" >nul
copy /y "README.ja.md" "dist\bedrop-ldn-host\" >nul
if exist "LICENSE" copy /y "LICENSE" "dist\bedrop-ldn-host\" >nul

rem Smoke test: bundled esptool + firmware lookup (exit code only,
rem the exe is windowed so it prints nothing). A windowed exe does
rem not block cmd, so use start /wait to actually wait for it to
rem exit; otherwise it can still be running (and locking its own
rem file) when the zip step starts.
start "" /wait "dist\bedrop-ldn-host\bedrop-ldn-host.exe" --internal-esptool version
if errorlevel 1 echo WARNING: bundled esptool smoke test failed.
start "" /wait "dist\bedrop-ldn-host\bedrop-ldn-host.exe" --self-test
if errorlevel 1 echo WARNING: self-test failed ^(firmware binary missing?^).

rem Make sure no smoke-test process is left holding the exe open.
call :kill_leftovers
call :wait_unlocked
if errorlevel 1 goto :fail

rem Zip with retries. Compress-Archive errors are non-terminating
rem by default (powershell still exits 0), so force a real exit
rem code and verify the zip exists and is non-empty.
set "ZIP_OK="
for /l %%I in (1,1,5) do (
  if not defined ZIP_OK (
    powershell -NoProfile -Command "$ErrorActionPreference='Stop'; try { Compress-Archive -Path 'dist\bedrop-ldn-host' -DestinationPath 'dist\bedrop-ldn-host-windows.zip' -Force } catch { Write-Host $_; exit 1 }"
    if not errorlevel 1 (
      for %%F in ("dist\bedrop-ldn-host-windows.zip") do if %%~zF gtr 0 set "ZIP_OK=1"
    )
    if not defined ZIP_OK (
      echo Zip attempt %%I failed; waiting and retrying...
      call :kill_leftovers
      timeout /t 2 /nobreak >nul
    )
  )
)
if not defined ZIP_OK (
  echo Zip creation failed after retries.
  goto :fail
)

echo.
echo Done:
echo   dist\bedrop-ldn-host\bedrop-ldn-host.exe
echo   dist\bedrop-ldn-host-windows.zip
pause
exit /b 0

:try
rem %~1 = candidate command; accept only Python 3.12+.
%~1 -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=%~1"
exit /b 0

:kill_leftovers
rem End any leftover smoke-test processes (ignore "not found").
taskkill /im bedrop-ldn-host.exe /f >nul 2>nul
taskkill /im bedrop-esptool-helper.exe /f >nul 2>nul
exit /b 0

:wait_unlocked
rem Wait until the exe can be opened for writing (not locked),
rem up to ~10 seconds. Returns errorlevel 1 on timeout.
set "LOCK_TRIES=0"
:wait_unlocked_loop
powershell -NoProfile -Command "try { $s=[IO.File]::Open('dist\bedrop-ldn-host\bedrop-ldn-host.exe','Open','ReadWrite','None'); $s.Close(); exit 0 } catch { exit 1 }"
if not errorlevel 1 exit /b 0
set /a LOCK_TRIES+=1
if %LOCK_TRIES% geq 10 (
  echo The exe file is still locked by another process.
  echo Close any running bedrop-ldn-host window and retry.
  exit /b 1
)
timeout /t 1 /nobreak >nul
goto :wait_unlocked_loop

:fail
echo Build failed. Check the messages above.
pause
exit /b 1
