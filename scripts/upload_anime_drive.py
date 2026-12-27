# -*- coding: utf-8 -*-
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

def main() -> None:
    if not os.environ.get("DHARMA_GAS_URL", "").strip():
        print("ℹ️ ข้ามการอัปโหลด Drive (ไม่มี DHARMA_GAS_URL)")
        return
    from dharma_drive_sync import upload_mp4_to_drive
    skip_dirs = {".git", "node_modules", "_v292_tmp", "_phys_tmp", "_delivery_out", "_segment_cache", "_patch_out", "_patch_cache"}
    skip_suffixes = ("_SHORT.mp4", "_tgcomp.mp4", "_v292mix.mp4", "_intro.mp4", "_outro.mp4", "_wm.mp4")
    mp4s = sorted(REPO_ROOT.rglob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    mp4s = [
        p for p in mp4s
        if "cooking_queue" not in str(p)
        and not any(part in skip_dirs for part in p.parts)
        and not p.name.endswith(skip_suffixes)
        and p.stat().st_size > 100_000
    ]
    if mp4s:
        ep_lbl = os.environ.get("EP_NUMBER") or mp4s[0].stem
        drive_ep = f"ANIME_{ep_lbl}"
        upload_mp4_to_drive(drive_ep, mp4s[0], story_mode="AUTO_ANIME")
        try:
            import production_delivery as _pd

            bundle = _pd.load_delivery_bundle()
            if bundle:
                _pd.deliver_companions_to_drive(drive_ep, bundle, story_mode="AUTO_ANIME")
        except Exception as _ce:
            print(f"⚠️ [Anime Companion Drive] ข้ามชั่วคราว: {str(_ce)[:100]}", flush=True)

if __name__ == "__main__":
    main()
