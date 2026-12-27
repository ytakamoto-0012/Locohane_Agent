@echo off
rem First-time setup of Locohane. Double-click this file (no administrator rights needed).
rem Everything is placed inside this folder; nothing is installed into Windows.
rem Works without the Internet when the folder was made by make_offline_kit.bat.
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set "SETUP_PY=%~dp0runtime\python\python.exe"
if exist "%SETUP_PY%" goto run
if not exist "%~dp0python_env.bat" goto get
call "%~dp0python_env.bat"
set "SETUP_PY=%LOCOHANE_PYTHON%"
if exist "%SETUP_PY%" goto run
:get
set "SETUP_PY=%~dp0runtime\python\python.exe"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\get_python.ps1" -Dest "%~dp0runtime\python"
if errorlevel 1 goto end
:run
"%SETUP_PY%" "%~dp0tools\setup_locohane.py" %*
:end
pause
