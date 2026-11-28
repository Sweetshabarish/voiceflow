# Creates a branded launcher beside this script. It does not launch the app,
# change file associations, or write to the Desktop or Start menu.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$appRoot = [System.IO.Path]::GetFullPath($PSScriptRoot)
$pythonWindowed = Join-Path $appRoot '.venv\Scripts\pythonw.exe'
$iconPath = Join-Path $appRoot 'voiceflow\assets\voiceflow.ico'
$shortcutPath = Join-Path $appRoot 'VoiceFlow.lnk'

if (-not (Test-Path -LiteralPath $pythonWindowed -PathType Leaf)) {
    throw 'VoiceFlow is not set up yet. Run launch.cmd once, then run create_shortcut.ps1 again.'
}
if (-not (Test-Path -LiteralPath $iconPath -PathType Leaf)) {
    throw "The VoiceFlow icon is missing: $iconPath"
}

$shell = $null
$shortcut = $null
$verification = $null
try {
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($shortcutPath)
    $shortcut.TargetPath = $pythonWindowed
    $shortcut.Arguments = '-m voiceflow'
    $shortcut.WorkingDirectory = $appRoot
    $shortcut.IconLocation = "${iconPath},0"
    $shortcut.Description = 'VoiceFlow - speak and type directly into your apps'
    # pythonw has no console; VoiceFlow itself starts hidden in the system tray.
    $shortcut.WindowStyle = 1
    $shortcut.Save()

    if (-not (Test-Path -LiteralPath $shortcutPath -PathType Leaf)) {
        throw 'Windows did not save the VoiceFlow shortcut.'
    }
    $verification = $shell.CreateShortcut($shortcutPath)
    if ($verification.TargetPath -ne $pythonWindowed -or
        $verification.Arguments -ne '-m voiceflow' -or
        $verification.WorkingDirectory -ne $appRoot -or
        $verification.IconLocation -ne "${iconPath},0") {
        throw 'The saved shortcut did not match the expected VoiceFlow launcher. Run this script again.'
    }
    Write-Output "Created $shortcutPath"
} finally {
    foreach ($comObject in @($verification, $shortcut, $shell)) {
        if ($null -ne $comObject -and [System.Runtime.InteropServices.Marshal]::IsComObject($comObject)) {
            [void][System.Runtime.InteropServices.Marshal]::FinalReleaseComObject($comObject)
        }
    }
}
