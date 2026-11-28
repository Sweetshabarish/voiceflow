"""Package reproducible sources without user data, keys, caches or toolchains."""
from pathlib import Path
import hashlib
import json
import os
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SKIP = {".venv", ".toolchains", ".test-output", ".gradle", "build", "dist", "__pycache__", ".pytest_cache", ".git", ".build", ".swiftpm", "DerivedData", "xcuserdata"}
ROOT_FILES = {"README.md", ".gitignore", "requirements.txt", "requirements.lock.txt", "launch.cmd", "setup.ps1", "create_shortcut.ps1", "start_voiceflow.pyw"}
SOURCE_DIRS = {"voiceflow", "platforms", "tests", "scripts", ".github"}


def main():
    destination = ROOT / "dist"
    destination.mkdir(exist_ok=True)
    archive = destination / "VoiceFlow-Source.zip"
    count = 0
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as output:
        for directory, folders, files in os.walk(ROOT):
            folders[:] = sorted(name for name in folders if name not in SKIP and (Path(directory) != ROOT or name in SOURCE_DIRS))
            for name in sorted(files):
                path = Path(directory) / name
                relative = path.relative_to(ROOT)
                if len(relative.parts) == 1 and name not in ROOT_FILES:
                    continue
                if name in {"local.properties", ".env"} or path.suffix in {".pyc", ".log", ".keystore", ".dpapi", ".lnk"}:
                    continue
                output.write(path, "VoiceFlow/" + relative.as_posix())
                count += 1
        output.write(destination / "validation.json", "VoiceFlow/VALIDATION.json")
    with zipfile.ZipFile(archive) as source:
        if source.testzip() is not None:
            raise SystemExit("Source ZIP verification failed")
    artifacts = {}
    for path in (destination / "VoiceFlow-Android-debug.apk", archive):
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        artifacts[path.name] = {"bytes": path.stat().st_size, "sha256": digest}
    (destination / "SHA256SUMS.txt").write_text("".join(f"{value['sha256']}  {name}\n" for name, value in artifacts.items()), encoding="utf-8")
    print(json.dumps({"source_files": count, "artifacts": artifacts}, indent=2))


if __name__ == "__main__":
    main()
