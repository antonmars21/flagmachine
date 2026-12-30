@echo off
REM Restart the Flask app (kills anything on port 5000, then relaunches)

REM === EDIT THIS PATH IF THE APP FOLDER MOVES ===
set "APP_DIR=C:\Users\anton\flagmachine\drag-drop-app"

set "PYTHON=C:\ProgramData\miniconda3\python.exe"

REM === Sailwave .blw template for the "Export for Sailwave" output.blw ===
REM EDIT THIS PATH FOR THIS MACHINE if the Sailwave folder lives elsewhere -
REM keep it identical to the BLW_TEMPLATE_PATH line in START.bat.
set "BLW_TEMPLATE_PATH=C:\Users\Public\Documents\Sailwave\Results\2026-2027_Season\A_Series\A_Series_2026-2027_unscored.blw"

REM Kill any existing Python processes on port 5000
for /f "tokens=5" %%a in ('netstat -aon ^| find ":5000" ^| find "LISTENING"') do taskkill /PID %%a /F

REM Wait a moment
timeout /t 2 /nobreak >nul

REM Start fresh Flask app with debug=True
cd /d "%APP_DIR%"
"%PYTHON%" app.py
