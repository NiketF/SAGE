@echo off
setlocal
set "SAGE_BOOTSTRAP=%~dp0scripts\launch_sage.py"
if exist "%~dp0.venv\Scripts\python.exe" goto project_python
python -I -c "import tomllib, struct; assert struct.calcsize('P') == 8" >nul 2>&1
if errorlevel 1 goto installed_launcher
python -I -B "%SAGE_BOOTSTRAP%" %*
exit /b %errorlevel%

:project_python
"%~dp0.venv\Scripts\python.exe" -I -c "import tomllib" >nul 2>&1
if errorlevel 1 (
    echo SAGE could not start the Python in .venv. Rename .venv and run run_sage.cmd again.
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -I -B "%SAGE_BOOTSTRAP%" %*
exit /b %errorlevel%

:installed_launcher
py -3 -I -c "import tomllib, struct; assert struct.calcsize('P') == 8" >nul 2>&1
if errorlevel 1 (
    echo SAGE could not find a compatible 64-bit Python. Install Python 3.11 or newer, then rerun run_sage.cmd.
    exit /b 1
)
py -3 -I -B "%SAGE_BOOTSTRAP%" %*
exit /b %errorlevel%
