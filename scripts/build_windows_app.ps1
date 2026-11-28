# Build a self-contained VoiceFlow for Windows (no Python needed on the friend's PC).
# Output: dist\VoiceFlow-Windows.zip  (language models are downloaded by the app on first run)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $root '.venv\Scripts\python.exe'
& $py -m pip install --quiet "pyinstaller>=6.16"
$work = Join-Path $root 'build'
if (Test-Path "$work\VoiceFlow") { Remove-Item -Recurse -Force "$work\VoiceFlow" }
& $py -m PyInstaller --noconfirm --clean --windowed --onedir --name VoiceFlow `
    --icon "$root\voiceflow\assets\voiceflow.ico" `
    --add-data "$root\voiceflow\assets;voiceflow\assets" --paths "$root" `
    --collect-all sherpa_onnx --collect-all ctranslate2 --collect-all faster_whisper `
    --collect-binaries onnxruntime --collect-data onnxruntime --collect-all sounddevice --collect-all _sounddevice_data `
    --collect-all av --collect-all vosk --collect-submodules pystray `
    --hidden-import PIL._tkinter_finder `
    --distpath "$work\dist" --workpath "$work\pyi" --specpath "$work" `
    "$root\start_voiceflow.pyw"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
$app = "$work\dist\VoiceFlow"
Copy-Item "dist\FRIEND-README.txt" "$app\READ ME FIRST.txt" -Force
$zip = Join-Path $root 'dist\VoiceFlow-Windows.zip'
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path $app -DestinationPath $zip -CompressionLevel Optimal
Get-Item $zip | Select-Object Name, Length
