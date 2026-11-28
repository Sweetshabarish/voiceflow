#!/usr/bin/env bash
# Build VoiceFlow.app and VoiceFlow-Mac.dmg on a Mac (Apple Silicon). Run from the VoiceFlow folder:
#   bash scripts/build_mac_app.sh
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
PY="${PYTHON:-python3}"
"$PY" -m venv .venv-mac
source .venv-mac/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-mac.txt "pyinstaller>=6.16"
python -m pip install vosk || echo "vosk unavailable: optional 'Hey VoiceFlow' wake word will be off"

rm -rf build/mac dist/mac
python -m PyInstaller --noconfirm --clean --windowed --onedir --name VoiceFlow \
  --osx-bundle-identifier app.voiceflow \
  --icon "$ROOT/voiceflow/assets/voiceflow-512.png" \
  --add-data "$ROOT/voiceflow/assets:voiceflow/assets" --paths "$ROOT" \
  --collect-all sherpa_onnx --collect-all ctranslate2 --collect-all faster_whisper \
  --collect-binaries onnxruntime --collect-data onnxruntime \
  --hidden-import sounddevice --collect-all _sounddevice_data --collect-all av \
  --collect-submodules pynput --hidden-import pynput.keyboard._darwin --hidden-import pynput.mouse._darwin \
  --distpath dist/mac --workpath build/mac --specpath build/mac \
  "$ROOT/start_voiceflow.pyw"

APP="dist/mac/VoiceFlow.app"
PLIST="$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Add :NSMicrophoneUsageDescription string 'VoiceFlow listens only while you dictate, and turns your speech into text on this Mac.'" "$PLIST" || true
/usr/libexec/PlistBuddy -c "Add :CFBundleDisplayName string VoiceFlow" "$PLIST" || true
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString 0.5" "$PLIST" || true
/usr/libexec/PlistBuddy -c "Add :LSMinimumSystemVersion string 12.0" "$PLIST" || true
# Ad-hoc signature: required to launch on Apple Silicon. Not notarized (no paid Apple account).
codesign --force --deep --sign - "$APP"

cp scripts/MAC-README.txt "dist/mac/READ ME FIRST.txt"
rm -f dist/VoiceFlow-Mac.dmg
hdiutil create -volname "VoiceFlow" -srcfolder dist/mac -ov -format UDZO dist/VoiceFlow-Mac.dmg
ls -lh dist/VoiceFlow-Mac.dmg
