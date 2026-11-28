"""Download verified, project-private Android build tools; no global install.

Run from Windows with Python 3.11+. Does not accept SDK licenses or build apps.
The SDK manager and Gradle are invoked separately after this preparation.
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[1] / ".toolchains"
REPOSITORY = "https://dl.google.com/android/repository/"


def read_url(url):
    with urllib.request.urlopen(url, timeout=90) as response:
        return response.read()


def download(name, url, expected, algorithm="sha256"):
    path = ROOT / "downloads" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        temporary = path.with_suffix(".partial")
        with urllib.request.urlopen(url, timeout=120) as response, temporary.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                output.write(chunk)
        temporary.replace(path)
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, algorithm).hexdigest()
    if actual.lower() != expected.lower():
        raise RuntimeError(f"Checksum mismatch for {name}; downloaded file has not been executed.")
    print(f"Verified {name}: {path.stat().st_size // 1024 // 1024} MB", flush=True)
    return path


def unpack(archive, target):
    target.mkdir(parents=True, exist_ok=True)
    marker = target / ".extracted"
    if marker.exists():
        return
    with zipfile.ZipFile(archive) as source:
        for item in source.infolist():
            if not (target / item.filename).resolve().is_relative_to(target.resolve()):
                raise RuntimeError("Archive contains a path outside the build-tools folder.")
        source.extractall(target)
    marker.write_text(archive.name, encoding="utf-8")


def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    repository = ET.fromstring(read_url(REPOSITORY + "repository2-1.xml"))
    package = next(p for p in repository if p.attrib.get("path") == "cmdline-tools;19.0")
    archive = next(a for a in package.find("archives") if a.findtext("host-os") == "windows")
    sdk_name = archive.findtext("complete/url")
    sdk_hash = archive.findtext("complete/checksum")
    jdk_url = "https://aka.ms/download-jdk/microsoft-jdk-21.0.13.1-windows-x64.zip"
    jdk_hash = re.search(r"\b[0-9a-fA-F]{64}\b", read_url(jdk_url + ".sha256sum.txt").decode()).group()
    gradle_url = "https://downloads.gradle.org/distributions/gradle-8.11.1-bin.zip"
    gradle_hash = read_url(gradle_url + ".sha256").decode().strip()
    jobs = [("jdk21.zip", jdk_url, jdk_hash, "sha256"),
            (sdk_name, REPOSITORY + sdk_name, sdk_hash, "sha1"),
            ("gradle-8.11.1-bin.zip", gradle_url, gradle_hash, "sha256")]
    with ThreadPoolExecutor(max_workers=3) as pool:
        paths = list(pool.map(lambda args: download(*args), jobs))
    unpack(paths[0], ROOT / "java")
    unpack(paths[1], ROOT / "android-sdk" / "cmdline-tools" / "19.0-package")
    unpack(paths[2], ROOT / "gradle")
    java_home = next((ROOT / "java").glob("*/bin/java.exe")).parents[1]
    sdk_manager = ROOT / "android-sdk/cmdline-tools/19.0-package/cmdline-tools/bin/sdkmanager.bat"
    config = {"java_home": str(java_home), "sdk_root": str(ROOT / "android-sdk"),
              "sdk_manager": str(sdk_manager), "gradle": str(ROOT / "gradle/gradle-8.11.1/bin/gradle.bat"),
              "gradle_user_home": str(ROOT / "gradle-cache"), "android_user_home": str(ROOT / "android-user"),
              "downloads": [{"name": name, "url": url, "checksum": digest, "algorithm": algorithm}
                            for name, url, digest, algorithm in jobs]}
    (ROOT / "build-tools.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    print("Project-private build tools ready. SDK licenses and platform packages still need setup.", flush=True)


if __name__ == "__main__":
    main()
