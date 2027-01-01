# -*- coding: utf-8 -*-
import re
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

SPRITE_DIRS = (
    REPO_ROOT / "assets" / "sprites" / "m06",
    REPO_ROOT / "assets" / "sprites" / "m07",
)
BANK_ROOT = REPO_ROOT / "assets" / "asset_bank"


def route_all_assets() -> int:
    moved = 0
    for sdir in SPRITE_DIRS:
        if not sdir.exists():
            continue
        for p in sorted(sdir.glob("*.png")):
            stem = p.stem.lower()
            if stem.startswith("prop__"):
                dst = BANK_ROOT / "props" / (stem[6:] + ".png")
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst)
                moved += 1
            # [V13.4 NO_DUP_CHAR_COPY] เก็บภาพตัวละครไว้ที่ assets/sprites/ จุดเดียว (drive_asset_bank สแกนตรงอยู่แล้ว)

    try:
        from drive_asset_bank import build_asset_catalog
        build_asset_catalog(repo_root=REPO_ROOT, out_path=REPO_ROOT / "assets" / "asset_catalog.json")
    except Exception as ex:
        print(f"⚠️ rebuild catalog skip: {ex}", flush=True)
    print(f"📦 [Route Asset Bank] จัดหมวด + รีสแกน asset_catalog.json สำเร็จ ({moved} ไฟล์)", flush=True)
    return moved


if __name__ == "__main__":
    route_all_assets()
