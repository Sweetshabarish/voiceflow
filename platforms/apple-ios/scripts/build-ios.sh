#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
xcodegen generate
swift test
xcodebuild -project VoiceFlowiOS.xcodeproj -scheme VoiceFlowiOS \
  -configuration Debug -destination 'generic/platform=iOS Simulator' \
  -derivedDataPath build/DerivedData CODE_SIGNING_ALLOWED=NO build
echo 'Unsigned simulator app: build/DerivedData/Build/Products/Debug-iphonesimulator/VoiceFlow.app'
