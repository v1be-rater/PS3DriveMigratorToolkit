@echo off
rem SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
rem PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
setlocal
cd /d "%~dp0"

rem --- self-elevate once (single UAC prompt) ---
fltmc >nul 2>&1
if errorlevel 1 (
  echo Requesting Administrator elevation...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

title PS3 PC-format + migration test
echo ============================================================
echo  PS3 PC-format + backup reload test (PNY SSD)
echo  Step 1: format SSD on PC (PS3 layout + VFLASH/CACHE copy)
echo  Step 2: migrate 80GB backup image + verify  (~30 min)
echo  Step 3: pre-boot filesystem audit
echo ============================================================
echo  NOTE: If progress looks frozen / the window title starts with
echo        "Select ...", click this window and press Enter or Space
echo        to resume (QuickEdit selection pauses the script output).
echo ============================================================
echo.
python -u "pc_format_test.py"
echo.
echo ============================================================
echo  Finished. Review the output above.
echo ============================================================
pause
