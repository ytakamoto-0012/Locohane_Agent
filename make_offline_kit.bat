@echo off
rem Collects everything Locohane needs into dist\, for a PC without the Internet.
rem Run this on a PC that is connected to the Internet. What is downloaded is listed first.
rem Only Windows itself is needed (no git, npm, bash or Python).
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set "KIT_PY=%~dp0dist\_work\python\python.exe"
if exist "%KIT_PY%" goto run
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\get_python.ps1" -Dest "%~dp0dist\_work\python"
if errorlevel 1 goto end
:run
"%KIT_PY%" "%~dp0tools\make_offline_kit.py" %*
:end
pause
