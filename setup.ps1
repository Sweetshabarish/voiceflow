param(
    [string]$PythonExe = 'python'
)

$ErrorActionPreference = 'Stop'
$appRoot = $PSScriptRoot
$venvRoot = Join-Path $appRoot '.venv'
$venvPython = Join-Path $venvRoot 'Scripts\python.exe'
$readyMarker = Join-Path $venvRoot '.setup-complete'
$requirementsFile = Join-Path $appRoot 'requirements.txt'
$lockFile = Join-Path $appRoot 'requirements.lock.txt'
if (Test-Path -LiteralPath $lockFile) { $requirementsFile = $lockFile }

try {
    Write-Host 'Setting up VoiceFlow in its own Python environment...' -ForegroundColor Cyan
    & $PythonExe -c "import struct, sys, tkinter; assert sys.version_info >= (3, 10), 'Python 3.10 or newer is required'; assert struct.calcsize('P') == 8, 'Please use 64-bit Python'; print('Using Python', sys.version.split()[0])"
    if ($LASTEXITCODE -ne 0) { throw 'Python must be 64-bit, version 3.10 or newer, with tkinter installed.' }

    if (-not (Test-Path -LiteralPath $venvPython)) {
        & $PythonExe -m venv $venvRoot
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the local Python environment.' }
    }

    if (Test-Path -LiteralPath $readyMarker) {
        Remove-Item -LiteralPath $readyMarker
    }
    & $venvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw 'Could not update pip. Check your internet connection and try again.' }

    # Prebuilt wheels avoid requiring a compiler on the user's PC.
    & $venvPython -m pip install --only-binary=:all: --no-binary=srt -r $requirementsFile
    if ($LASTEXITCODE -ne 0) {
        throw 'Dependency installation failed. Check the error above. If a wheel is unavailable for your Python version, install 64-bit Python 3.13 and run setup.ps1 with -PythonExe set to its full python.exe path in a fresh copy of this app folder.'
    }

    & $venvPython -c "import tkinter, sounddevice, faster_whisper, pystray, PIL, vosk; print('VoiceFlow dependencies are ready.')"
    if ($LASTEXITCODE -ne 0) { throw 'Dependencies installed, but a runtime import failed. Check the error above.' }

    Set-Content -LiteralPath $readyMarker -Value 'ready' -Encoding ASCII
    Write-Host 'Setup complete. Open launch.cmd to start VoiceFlow.' -ForegroundColor Green
} catch {
    Write-Host ''
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
