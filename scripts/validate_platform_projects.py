"""Check native project wiring on Windows; does not claim to compile Apple code."""
import json
from pathlib import Path
import plistlib
import struct
import xml.etree.ElementTree as ET

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = ROOT / "platforms"


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def plist(path):
    with path.open("rb") as stream:
        return plistlib.load(stream)


def validate_apple(folder):
    project = yaml.safe_load((folder / "project.yml").read_text(encoding="utf-8"))
    for name, target in project["targets"].items():
        for source in target.get("sources", []):
            path = source if isinstance(source, str) else source["path"]
            require((folder / path).exists(), f"{name}: missing source {path}")
        settings = target.get("settings", {}).get("base", {})
        for key in ("INFOPLIST_FILE", "CODE_SIGN_ENTITLEMENTS"):
            if key in settings:
                parsed = plist(folder / settings[key])
                require(bool(parsed), f"{name}: empty {key}")
        require("info" not in target and "entitlements" not in target,
                f"{name}: generated plist blocks can overwrite the checked-in platform permissions")
    mode = project["settings"]["base"]["SWIFT_VERSION"]
    require(str(mode) in ("5", "5.0", "6", "6.0"), f"Invalid Swift language mode: {mode}")
    for asset in folder.rglob("Contents.json"):
        content = json.loads(asset.read_text(encoding="utf-8-sig"))
        for item in content.get("images", []):
            if "filename" not in item:
                continue
            path = asset.parent / item["filename"]
            require(path.is_file(), f"Missing asset: {path}")
            if path.suffix == ".png":
                data = path.read_bytes()
                require(data[:8] == b"\x89PNG\r\n\x1a\n", f"Invalid PNG: {path}")
                width, height = struct.unpack(">II", data[16:24])
                if "size" in item:
                    expected = int(float(item["size"].split("x")[0]) * int(item.get("scale", "1x")[:-1]))
                    require((width, height) == (expected, expected), f"Wrong app-icon size: {path}")
    print(f"{folder.name}: project references, plists, entitlements and image sizes checked")


def main():
    for name in ("apple-ios", "macos"):
        validate_apple(PLATFORMS / name)
    ios = PLATFORMS / "apple-ios"
    app = plist(ios / "Config/App-Info.plist")
    keyboard = plist(ios / "Config/Keyboard-Info.plist")
    require(app.get("NSMicrophoneUsageDescription") and app.get("NSSpeechRecognitionUsageDescription"), "iOS usage descriptions missing")
    require("audio" in app.get("UIBackgroundModes", []), "Active-session background audio declaration missing")
    require(app["VoiceFlowAppGroup"] == keyboard["VoiceFlowAppGroup"] == "$(APP_GROUP_IDENTIFIER)", "App Group configuration mismatch")
    for name in ("App", "Keyboard"):
        require(plist(ios / f"Config/{name}.entitlements")["com.apple.security.application-groups"] == ["$(APP_GROUP_IDENTIFIER)"], "App Group entitlement mismatch")
    require(keyboard["NSExtension"]["NSExtensionPointIdentifier"] == "com.apple.keyboard-service", "Wrong keyboard extension point")
    android = PLATFORMS / "android"
    reports = sorted((android / "app/build/test-results/testDebugUnitTest").glob("TEST-*.xml"))
    require(reports, "Android JVM test results missing")
    tests = failures = errors = 0
    for report in reports:
        root = ET.parse(report).getroot()
        tests += int(root.attrib["tests"])
        failures += int(root.attrib["failures"])
        errors += int(root.attrib["errors"])
    require(failures == errors == 0, "Android unit tests failed")
    lint = ET.parse(android / "app/build/reports/lint-results-debug.xml").getroot()
    issues = list(lint.findall("issue"))
    require(not any(item.attrib["severity"] in ("Error", "Fatal") for item in issues), "Android lint errors remain")
    report = {"android": {"jvm_tests_passed": tests, "lint_errors": 0,
                          "lint_warnings": len(issues), "device_tested": False,
                          "apk": "VoiceFlow-Android-debug.apk", "signing": "development debug key"},
              "apple": {"configuration_checked": True, "native_compiled": False,
                        "swift_tests_executed": False, "reason": "No Mac or Xcode available"}}
    (ROOT / "dist").mkdir(exist_ok=True)
    (ROOT / "dist/validation.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
