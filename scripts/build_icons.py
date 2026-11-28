"""Export VoiceFlow's vector geometry at Windows icon sizes.

The three rounded voice bars stay readable at 16px. The ICO includes native
small sizes, so Windows does not need to squeeze a large illustrated logo.
"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "voiceflow" / "assets"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256, 512)


def render(size):
    scale = 8
    pixels = size * scale
    factor = pixels / 64
    image = Image.new("RGBA", (pixels, pixels), (0, 0, 0, 0))
    mask = Image.new("L", image.size)
    ImageDraw.Draw(mask).rounded_rectangle(tuple(round(v * factor) for v in (2, 2, 62, 62)), radius=round(16 * factor), fill=255)
    gradient = Image.new("RGBA", image.size)
    draw = ImageDraw.Draw(gradient)
    top, bottom = (229, 250, 183), (197, 235, 136)
    for y in range(pixels):
        t = max(0, min(1, (y / factor - 2) / 60))
        color = tuple(round(a + (b - a) * t) for a, b in zip(top, bottom))
        draw.line((0, y, pixels, y), fill=(*color, 255))
    image.paste(gradient, (0, 0), mask)
    draw = ImageDraw.Draw(image)
    for box in ((15, 24, 23, 40), (28, 15, 36, 49), (41, 20, 49, 44)):
        draw.rounded_rectangle(tuple(round(v * factor) for v in box), radius=round(4 * factor), fill="#172021")
    return image.resize((size, size), Image.Resampling.LANCZOS)


def build():
    ASSETS.mkdir(parents=True, exist_ok=True)
    images = {size: render(size) for size in SIZES}
    for size, icon in images.items():
        icon.save(ASSETS / f"voiceflow-{size}.png")
    images[256].save(ASSETS / "voiceflow.ico", format="ICO", bitmap_format="bmp", sizes=[(size, size) for size in SIZES if size <= 256], append_images=[images[size] for size in SIZES if size < 256])

    # A review sheet shows both the logo and the sizes used by Windows.
    sheet = Image.new("RGB", (880, 390), "#101315")
    draw = ImageDraw.Draw(sheet)
    font_dir = Path("C:/Windows/Fonts")
    title = ImageFont.truetype(str(font_dir / "seguisb.ttf"), 46)
    small = ImageFont.truetype(str(font_dir / "segoeui.ttf"), 15)
    sheet.paste(images[256], (48, 50), images[256])
    draw.text((350, 75), "voiceflow", font=title, fill="#F1F3EF")
    draw.text((353, 143), "Speak. Type. Flow.", font=small, fill="#A1AFB4")
    draw.line((353, 194, 816, 194), fill="#30383D", width=1)
    x = 353
    for size in (16, 24, 32, 48, 64):
        icon = images[size]
        sheet.paste(icon, (x + (64 - size) // 2, 226 + (64 - size) // 2), icon)
        draw.text((x + 12, 309), f"{size}px", font=small, fill="#A1AFB4")
        x += 94
    sheet.save(ASSETS / "voiceflow-preview.png")


if __name__ == "__main__":
    build()
