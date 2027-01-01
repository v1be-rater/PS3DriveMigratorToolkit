@echo off
rem SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
rem PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title PS3 Drive Migrator Toolkit - Setup

echo ============================================================
echo   PS3 Drive Migrator Toolkit - one-click setup
echo ============================================================
echo.
echo This will:
echo   1. Find and verify Python 3.10+ (or open the official download page)
echo   2. Install the "cryptography" package
echo   3. Test the crypto self-test
echo   4. Launch the Toolkit (you will get a UAC prompt)
echo.
echo Press any key to continue, or close this window to cancel...
pause >nul

set "PY="
set "PYFLAGS="
if defined PS3_PYTHON (
  call :TryPython "%PS3_PYTHON%"
  if not defined PY (
    echo PS3_PYTHON is not a working Python 3.10+ interpreter: %PS3_PYTHON%
    pause
    exit /b 1
  )
)
for %%P in (python.exe) do if not defined PY if not "%%~$PATH:P"=="" call :TryPython "%%~$PATH:P"
if not defined PY (
  for %%D in ("C:\Python315\python.exe" "C:\Python314\python.exe" "C:\Python313\python.exe" "C:\Python312\python.exe" "C:\Python311\python.exe" "C:\Python310\python.exe" "%LOCALAPPDATA%\Programs\Python\Python315\python.exe" "%LOCALAPPDATA%\Programs\Python\Python314\python.exe" "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" "%LOCALAPPDATA%\Programs\Python\Python310\python.exe") do (
    if not defined PY if exist %%D call :TryPython "%%~D"
  )
)
for %%P in (py.exe) do if not defined PY if not "%%~$PATH:P"=="" call :TryLauncher "%%~$PATH:P"

if not defined PY (
  echo Python 3.10+ was not found. Opening the official Python download page...
  echo Install Python 3.10+ and tick "Add python.exe to PATH", then re-run setup.bat.
  start https://www.python.org/downloads/
  pause
  exit /b 1
)
echo Using Python: %PY% %PYFLAGS%
"%PY%" %PYFLAGS% --version
if errorlevel 1 (
  echo The selected Python interpreter could not be started.
  pause
  exit /b 1
)

echo.
echo Installing dependencies (cryptography)...
"%PY%" %PYFLAGS% -m pip install --disable-pip-version-check -r "%~dp0requirements.txt"
if errorlevel 1 (
  echo.
  echo pip install failed. Check your internet connection and re-run setup.bat.
  pause
  exit /b 1
)

echo.
echo Running crypto self-test...
"%PY%" %PYFLAGS% -u "%~dp0ps3_drive_migrator.py" selftest
if errorlevel 1 (
  echo.
  echo Self-test FAILED. Please report this (include this window's output).
  pause
  exit /b 1
)

echo.
echo Setup OK. Launching PS3 Drive Migrator Toolkit...
echo (Accept the UAC prompt - raw disk access needs Administrator.)
if not "%PYFLAGS%"=="" goto launch
set "PS3_PYTHON=%PY%"
:launch
if exist "%~dp0wpf\publish\PS3DriveMigratorToolkit.exe" (
  start "" "%~dp0wpf\publish\PS3DriveMigratorToolkit.exe"
) else (
  start "" "%PY%" %PYFLAGS% "%~dp0gui.pyw"
)
exit /b 0

:TryPython
"%~1" -c "import sys; assert sys.version_info >= (3,10), 'Python 3.10+ required'" >nul 2>&1
if errorlevel 1 exit /b 1
set "PY=%~1"
set "PYFLAGS="
exit /b 0

:TryLauncher
"%~1" -3 -c "import sys; assert sys.version_info >= (3,10), 'Python 3.10+ required'" >nul 2>&1
if errorlevel 1 exit /b 1
set "PY=%~1"
set "PYFLAGS=-3"
exit /b 0
