"""สร้างไอคอนโปรแกรมและรูปโลโก้สำหรับหน้าจอ จากไฟล์ในโฟลเดอร์ logo/

- assets/borderwatch.ico  ไอคอนโปรแกรม (.exe) จากตรากองกำลังสุรศักดิ์มนตรี
- web/img/*.png           โลโก้ที่หน้าจอใช้ (ตราหลัก, RAVEN UAV TEAM, บริษัท, favicon)
"""
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
LOGO = ROOT / "logo"
IMG = ROOT / "web" / "img"
ICO = ROOT / "assets" / "borderwatch.ico"


def trimmed(name: str) -> Image.Image:
    im = Image.open(LOGO / name).convert("RGBA")
    return im.crop(im.getbbox())


def fit_h(im: Image.Image, h: int) -> Image.Image:
    return im.resize((round(im.width * h / im.height), h), Image.LANCZOS)


def square(im: Image.Image) -> Image.Image:
    s = max(im.size)
    out = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    out.paste(im, ((s - im.width) // 2, (s - im.height) // 2), im)
    return out


def main() -> None:
    IMG.mkdir(parents=True, exist_ok=True)
    ICO.parent.mkdir(exist_ok=True)
    emblem = trimmed("logo หลัก.png")
    fit_h(emblem, 160).save(IMG / "emblem.png", optimize=True)
    fit_h(trimmed("logo รอง.png"), 160).save(IMG / "raven.png", optimize=True)
    fit_h(Image.open(LOGO / "บริษัท.jpg").convert("RGB"), 80).save(IMG / "ddm.png", optimize=True)
    sq = square(emblem)
    sq.resize((64, 64), Image.LANCZOS).save(IMG / "favicon.png", optimize=True)
    sq.resize((256, 256), Image.LANCZOS).save(
        ICO, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("saved", ICO, "and", IMG)


if __name__ == "__main__":
    main()
