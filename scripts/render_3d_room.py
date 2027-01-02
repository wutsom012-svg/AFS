#!/usr/bin/env python3
"""
Headless Playwright exporter for `tools/room_studio/` (LHOPLAY Soft 2.5D 3D Room Studio).

Renders exact 1920x1080 PNGs for 4 locked camera angles (`wide`, `ots_left`, `ots_right`, `45deg`)
plus paired `<room>_<angle>_fg_mask.png` transparent foreground occluder masks using the exact
same Three.js camera matrix. Zero GPU required (uses Chromium SwiftShader on GitHub Actions CPU).

Supports Creation-vs-Skill-Reuse caching via `tools/room_studio/room_registry.json`:
  - Round 1 (Creation): renders missing angles via Playwright, verifies 1920x1080 + RGBA mask,
    and records verified entries (`weight=0.5`).
  - Round 2+ (Skill Reuse): skips Playwright (`playwright_called=false`) when verified pairs
    are already intact on disk and bumps reuse weight (`+1.0`).
"""
from __future__ import annotations

import argparse
import base64
import functools
import http.server
import json
import re
import socketserver
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore[assignment]

REPO_ROOT = Path(__file__).resolve().parent.parent
ROOM_STUDIO_DIR = REPO_ROOT / "tools" / "room_studio"
RECIPES_JS_PATH = ROOM_STUDIO_DIR / "recipes.js"
DEFAULT_REGISTRY_PATH = ROOM_STUDIO_DIR / "room_registry.json"

LOCKED_ANGLES: Tuple[str, ...] = ("wide", "ots_left", "ots_right", "45deg")
LIGHTING_MODES: Tuple[str, ...] = ("day", "warm_evening", "night")


def list_available_rooms(recipes_path: Path = RECIPES_JS_PATH) -> List[str]:
    """Parse room IDs declared inside `tools/room_studio/recipes.js` without needing Node."""
    text = Path(recipes_path).read_text(encoding="utf-8")
    return re.findall(r"\bid:\s*'([a-z0-9_]+)'", text)


def build_output_filenames(room_id: str, angle: str, lighting: str = "day") -> Tuple[str, str]:
    """Return `(bg_filename, fg_mask_filename)` compatible with `scene_renderer.find_paired_fg_mask`."""
    suffix = "" if lighting == "day" else f"_{lighting}"
    stem = f"{room_id}_{angle}{suffix}"
    return f"{stem}.png", f"{stem}_fg_mask.png"


def decode_png_data_url(data_url: str) -> bytes:
    """Decode a `data:image/png;base64,...` string into raw PNG bytes."""
    prefix = "data:image/png;base64,"
    if not str(data_url).startswith(prefix):
        raise ValueError("Expected data:image/png;base64,... payload")
    return base64.b64decode(str(data_url)[len(prefix):])


def validate_exported_pair(bg_path: Path, fg_mask_path: Path, *, expected_size: Tuple[int, int] = (1920, 1080)) -> Dict[str, Any]:
    """Verify both files exist, match `expected_size`, and `_fg_mask.png` preserves RGBA transparency."""
    if not bg_path.is_file() or not fg_mask_path.is_file():
        raise FileNotFoundError(f"Missing exported pair: {bg_path}, {fg_mask_path}")
    info: Dict[str, Any] = {
        "bg": str(bg_path),
        "fg_mask": str(fg_mask_path),
        "bg_bytes": bg_path.stat().st_size,
        "fg_mask_bytes": fg_mask_path.stat().st_size,
    }
    if Image is not None:
        with Image.open(bg_path) as b_im:
            if b_im.size != expected_size:
                raise ValueError(f"BG size mismatch: {b_im.size} != {expected_size}")
        with Image.open(fg_mask_path) as f_im:
            if f_im.size != expected_size:
                raise ValueError(f"FG mask size mismatch: {f_im.size} != {expected_size}")
            if f_im.mode != "RGBA":
                raise ValueError(f"FG mask must be RGBA, got {f_im.mode}")
            alpha_min, alpha_max = f_im.getchannel("A").getextrema()
            info["fg_alpha_min"] = int(alpha_min)
            info["fg_alpha_max"] = int(alpha_max)
    return info


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def _start_static_server(directory: Path) -> Tuple[socketserver.TCPServer, int]:
    handler = functools.partial(_QuietHandler, directory=str(directory))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, int(port)


def render_room_headless(
    room_id: str,
    out_dir: Path,
    *,
    angles: Sequence[str] = LOCKED_ANGLES,
    lighting: str = "day",
    width: int = 1920,
    height: int = 1080,
    studio_dir: Path = ROOM_STUDIO_DIR,
    playwright_factory: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Render `angles` for `room_id` via Playwright Chromium and save BG + `_fg_mask.png` pairs."""
    available = list_available_rooms(studio_dir / "recipes.js")
    if room_id not in available:
        raise ValueError(f"Unknown room '{room_id}'. Available: {available}")
    if lighting not in LIGHTING_MODES:
        raise ValueError(f"Unknown lighting '{lighting}'. Valid: {LIGHTING_MODES}")

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    if playwright_factory is None:
        from playwright.sync_api import sync_playwright

        playwright_factory = sync_playwright

    httpd, port = _start_static_server(studio_dir)
    results: List[Dict[str, Any]] = []
    try:
        url = f"http://127.0.0.1:{port}/index.html?headless=1"
        with playwright_factory() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                    "--enable-webgl",
                    "--ignore-gpu-blocklist",
                ],
            )
            page = browser.new_page(viewport={"width": width, "height": height})
            page.goto(url, wait_until="networkidle", timeout=60000)
            page.wait_for_function("() => Boolean(window.__LHOPLAY_ROOM_STUDIO__)", timeout=30000)

            for ang in angles:
                payload = page.evaluate(
                    "([r, a, l, w, h]) => window.__LHOPLAY_ROOM_STUDIO__.renderAngle(r, a, l, w, h)",
                    [room_id, ang, lighting, int(width), int(height)],
                )
                bg_name, fg_name = build_output_filenames(room_id, ang, lighting=lighting)
                bg_file = out_path / bg_name
                fg_file = out_path / fg_name
                bg_file.write_bytes(decode_png_data_url(payload["fullPng"]))
                fg_file.write_bytes(decode_png_data_url(payload["fgMaskPng"]))
                results.append(validate_exported_pair(bg_file, fg_file, expected_size=(int(width), int(height))))

            browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()

    return results


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Export LHOPLAY 3D room PNGs + paired _fg_mask.png via Playwright.")
    parser.add_argument("--room", default="uni_foodshop", help="Room recipe ID (e.g. uni_foodshop, uni_dorm)")
    parser.add_argument("--lighting", default="day", choices=LIGHTING_MODES, help="Lighting mood preset")
    parser.add_argument("--angles", default=",".join(LOCKED_ANGLES), help="Comma-separated camera angles")
    parser.add_argument("--width", type=int, default=1920, help="Output width in pixels")
    parser.add_argument("--height", type=int, default=1080, help="Output height in pixels")
    parser.add_argument("--out-dir", default="assets/cutout_drama/backgrounds", help="Output directory")
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY_PATH), help="Path to room_registry.json skill cache")
    parser.add_argument("--force", action="store_true", help="Force re-render even if verified in room_registry.json")
    parser.add_argument("--list-rooms", action="store_true", help="List available room recipe IDs and exit")
    args = parser.parse_args(argv)

    if args.list_rooms:
        print(json.dumps({"rooms": list_available_rooms(), "angles": list(LOCKED_ANGLES), "lighting": list(LIGHTING_MODES)}, ensure_ascii=False))
        return 0

    angles = [a.strip() for a in str(args.angles).split(",") if a.strip()]
    from engine.cutout_drama.skill_reuse_registry import resolve_or_render_room

    summary = resolve_or_render_room(
        args.room,
        Path(args.out_dir),
        angles=angles,
        lighting=args.lighting,
        width=args.width,
        height=args.height,
        registry_path=Path(args.registry),
        force_rerender=bool(args.force),
        renderer_fn=render_room_headless,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
