@echo off
rem SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
rem PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
setlocal
cd /d "%~dp0"
set "PYW="
if defined PS3_PYTHON if exist "%PS3_PYTHON%" (
  for %%I in ("%PS3_PYTHON%") do if exist "%%~dpIpythonw.exe" set "PYW=%%~dpIpythonw.exe"
)
for %%P in (pythonw.exe) do if not defined PYW if not "%%~$PATH:P"=="" set "PYW=%%~$PATH:P"
for %%D in ("C:\Python315\pythonw.exe" "C:\Python314\pythonw.exe" "C:\Python313\pythonw.exe" "C:\Python312\pythonw.exe" "C:\Python311\pythonw.exe" "C:\Python310\pythonw.exe" "%LOCALAPPDATA%\Programs\Python\Python315\pythonw.exe" "%LOCALAPPDATA%\Programs\Python\Python314\pythonw.exe" "%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe" "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" "%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe" "%LOCALAPPDATA%\Programs\Python\Python310\pythonw.exe") do (
  if not defined PYW if exist %%D set "PYW=%%~D"
)
if not defined PYW (
  echo Could not find Python 3.10+ pythonw.exe. Run setup.bat or use the native WPF Toolkit.
  pause
  exit /b 1
)
"%PYW%" -c "import sys; assert sys.version_info >= (3,10), 'Python 3.10+ required'"
if errorlevel 1 (
  echo Python 3.10+ is required: %PYW%
  pause
  exit /b 1
)
start "" "%PYW%" "%~dp0gui.pyw"
