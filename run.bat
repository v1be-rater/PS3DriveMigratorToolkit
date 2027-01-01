@echo off
rem SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
rem PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
setlocal
cd /d "%~dp0"
set "PY="
set "PYFLAGS="
if defined PS3_PYTHON if exist "%PS3_PYTHON%" set "PY=%PS3_PYTHON%"
for %%P in (python.exe) do if not defined PY if not "%%~$PATH:P"=="" set "PY=%%~$PATH:P"
for %%P in (py.exe) do if not defined PY if not "%%~$PATH:P"=="" (
  set "PY=%%~$PATH:P"
  set "PYFLAGS=-3"
)
if not defined PY (
  echo Python 3.10+ was not found. Run setup.bat first or set PS3_PYTHON.
  pause
  exit /b 1
)
"%PY%" %PYFLAGS% -c "import sys; assert sys.version_info >= (3,10), 'Python 3.10+ required'"
if errorlevel 1 (
  echo Python 3.10+ is required: %PY%
  pause
  exit /b 1
)
"%PY%" %PYFLAGS% -u "%~dp0ps3_drive_migrator.py" %*
if errorlevel 1 pause
