#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [[ "$(uname -s)" != Darwin ]]; then
  echo "This native project needs macOS with Xcode. Windows cannot compile the Apple frameworks."
  exit 1
fi
command -v xcodegen >/dev/null || { echo "Install XcodeGen, then rerun this script."; exit 1; }
xcodebuild -version
xcodegen generate
swift test
xcodebuild -project VoiceFlowMac.xcodeproj -scheme VoiceFlowMac \
  -configuration Debug -destination 'platform=macOS' \
  -derivedDataPath build/DerivedData CODE_SIGNING_ALLOWED=NO build
echo "Unsigned compile artifact: build/DerivedData/Build/Products/Debug/VoiceFlow.app"
echo "Use Xcode with your own development signing configuration for permission and runtime validation."
