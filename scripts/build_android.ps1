param(
    [switch]$InstallSdk,
    [switch]$SkipChecks
)
$ErrorActionPreference = 'Stop'
$voiceFlowRoot = Split-Path -Parent $PSScriptRoot
$voiceFlowConfig = Join-Path $voiceFlowRoot '.toolchains\build-tools.json'
if (-not (Test-Path -LiteralPath $voiceFlowConfig)) {
    throw 'First run: .venv\Scripts\python.exe scripts\setup_android_build.py'
}
$voiceFlowTools = Get-Content -LiteralPath $voiceFlowConfig -Raw | ConvertFrom-Json
$env:JAVA_HOME = $voiceFlowTools.java_home
$env:ANDROID_SDK_ROOT = $voiceFlowTools.sdk_root
$env:ANDROID_HOME = $voiceFlowTools.sdk_root
$env:GRADLE_USER_HOME = $voiceFlowTools.gradle_user_home
$env:ANDROID_USER_HOME = $voiceFlowTools.android_user_home
$env:PATH = (Join-Path $env:JAVA_HOME 'bin') + [IO.Path]::PathSeparator + $env:PATH
New-Item -ItemType Directory -Force -Path $env:ANDROID_USER_HOME | Out-Null
if ($InstallSdk) {
    $voiceFlowLicenseLog = Join-Path $voiceFlowRoot '.toolchains\sdk-licenses.log'
    (1..40 | ForEach-Object { 'y' }) | & $voiceFlowTools.sdk_manager "--sdk_root=$env:ANDROID_SDK_ROOT" --licenses *> $voiceFlowLicenseLog
    if ($LASTEXITCODE -ne 0) { throw "SDK license setup failed. See $voiceFlowLicenseLog" }
    & $voiceFlowTools.sdk_manager "--sdk_root=$env:ANDROID_SDK_ROOT" 'platform-tools' 'platforms;android-35' 'build-tools;35.0.0'
    if ($LASTEXITCODE -ne 0) { throw 'Android SDK package setup failed.' }
}
$voiceFlowProject = Join-Path $voiceFlowRoot 'platforms\android'
$voiceFlowTasks = @('assembleDebug')
if (-not $SkipChecks) { $voiceFlowTasks += @('testDebugUnitTest', 'lintDebug') }
& $voiceFlowTools.gradle --project-dir $voiceFlowProject --no-daemon --console=plain @voiceFlowTasks
if ($LASTEXITCODE -ne 0) { throw 'Android build or checks failed.' }
$voiceFlowApk = Join-Path $voiceFlowProject 'app\build\outputs\apk\debug\app-debug.apk'
if (-not (Test-Path -LiteralPath $voiceFlowApk)) { throw 'Build completed without the expected APK.' }
$voiceFlowDist = Join-Path $voiceFlowRoot 'dist'
New-Item -ItemType Directory -Force -Path $voiceFlowDist | Out-Null
$voiceFlowOutput = Join-Path $voiceFlowDist 'VoiceFlow-Android-debug.apk'
Copy-Item -LiteralPath $voiceFlowApk -Destination $voiceFlowOutput -Force
Get-FileHash -LiteralPath $voiceFlowOutput -Algorithm SHA256
Write-Output "Android test installer: $voiceFlowOutput"
