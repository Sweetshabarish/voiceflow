"""One icon source for the window, taskbar, tray, and app navigation."""
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"


def asset_path(name: str) -> Path:
    return ASSETS / name


def icon_path() -> Path:
    return asset_path("voiceflow.ico")


def icon_image(size: int = 64):
    from PIL import Image

    path = asset_path(f"voiceflow-{size}.png")
    with Image.open(path if path.exists() else asset_path("voiceflow-256.png")) as source:
        result = source.convert("RGBA")
    if result.size != (size, size):
        result = result.resize((size, size), Image.Resampling.LANCZOS)
    return result
