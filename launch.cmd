@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" goto setup
if not exist ".venv\.setup-complete" goto setup
goto launch

:setup
echo VoiceFlow needs a one-time setup. This downloads the speech libraries.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
if errorlevel 1 (
    echo.
    echo Setup could not finish. The error is shown above.
    pause
    exit /b 1
)

:launch
start "" /D "%~dp0" "%~dp0.venv\Scripts\pythonw.exe" -m voiceflow
exit /b 0
