#!/usr/bin/env python3
import io
import os
import re
from collections import deque
from pathlib import Path
from typing import Optional

import numpy as np
import requests
from PIL import Image

RAW_DIR = Path("assets/characters_raw")
OUT_DIR = Path("assets/sprites/m07")
RAW_DIR.mkdir(parents=True, exist_ok=True)
OUT_DIR.mkdir(parents=True, exist_ok=True)

VALID_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def _edt_1d(f: np.ndarray) -> np.ndarray:
    n = f.shape[0]
    v = np.zeros(n, dtype=np.int32)
    z = np.empty(n + 1, dtype=np.float64)
    k = 0
    v[0] = 0
    z[0] = -np.inf
    z[1] = np.inf
    for q in range(1, n):
        fq = f[q]
        while True:
            r = v[k]
            s = ((fq + q * q) - (f[r] + r * r)) / (2.0 * (q - r))
            if s <= z[k]:
                k -= 1
                if k < 0:
                    k = 0
                    break
            else:
                break
        k += 1
        v[k] = q
        z[k] = s
        z[k + 1] = np.inf
    out = np.empty(n, dtype=np.float64)
    k = 0
    for q in range(n):
        while z[k + 1] < q:
            k += 1
        d = q - v[k]
        out[q] = d * d + f[v[k]]
    return out


def exact_edt_2d(binary_fg: np.ndarray) -> np.ndarray:
    try:
        from scipy.ndimage import distance_transform_edt
        return distance_transform_edt(~binary_fg)
    except Exception:
        h, w = binary_fg.shape
        g = np.where(binary_fg, 0.0, 1e12)
        tmp = np.empty_like(g)
        for x in range(w):
            tmp[:, x] = _edt_1d(g[:, x])
        out = np.empty_like(g)
        for y in range(h):
            out[y, :] = _edt_1d(tmp[y, :])
        return np.sqrt(np.maximum(0.0, out))


def strip_exterior_white_to_ink(im: Image.Image, white_thresh: int = 236) -> Image.Image:
    """ล้างพื้นหลังขาว/ขอบสติกเกอร์หยักเก่าจากขอบนอกเข้าหาเส้นตัดหมึกเข้ม ไม่แตะตาขาว/พื้นรองเท้าด้านใน"""
    rgba = im.convert("RGBA")
    arr = np.array(rgba)
    h, w, _ = arr.shape
    r, g, b, a = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2], arr[:, :, 3]
    is_ext = (a < 220) | ((r >= white_thresh) & (g >= white_thresh) & (b >= white_thresh))
    vis = np.zeros((h, w), dtype=bool)
    q = deque()
    for x in range(w):
        for y in (0, h - 1):
            if is_ext[y, x] and not vis[y, x]:
                vis[y, x] = True
                q.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if is_ext[y, x] and not vis[y, x]:
                vis[y, x] = True
                q.append((y, x))
    while q:
        cy, cx = q.popleft()
        for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
            if 0 <= ny < h and 0 <= nx < w and not vis[ny, nx] and is_ext[ny, nx]:
                vis[ny, nx] = True
                q.append((ny, nx))
    out = arr.copy()
    out[vis, 3] = 0
    fg = out[:, :, 3] > 180
    dist_to_bg = exact_edt_2d(~fg)
    edge_white = fg & (dist_to_bg <= 1.6) & (r > 215) & (g > 215) & (b > 215)
    out[edge_white, 3] = 0
    return Image.fromarray(out, "RGBA")


_REMBG_ANIME_SESSION = None


def _get_rembg_anime_session():
    global _REMBG_ANIME_SESSION
    if _REMBG_ANIME_SESSION is None:
        from rembg import new_session

        _REMBG_ANIME_SESSION = new_session("isnet-anime")
    return _REMBG_ANIME_SESSION


def within_distance_to_false(mask: np.ndarray, radius: float) -> np.ndarray:
    """
    Return boolean mask of True pixels in `mask` whose Euclidean distance to the nearest
    False pixel is `<= radius` (exact equivalent of `scipy.ndimage.distance_transform_edt(mask) <= radius`).
    Uses `scipy.ndimage` when available, with a fast exact pure-NumPy circular-disk fallback.
    """
    m = np.asarray(mask, dtype=bool)
    if not m.any():
        return np.zeros_like(m, dtype=bool)
    bg = ~m
    if not bg.any():
        return np.zeros_like(m, dtype=bool)
    try:
        from scipy.ndimage import distance_transform_edt

        return m & (distance_transform_edt(m) <= float(radius))
    except ImportError:
        pass

    import math

    h, w = m.shape
    r_ceil = int(math.ceil(float(radius)))
    r_sq = float(radius) * float(radius)
    bg_pad = np.pad(bg, ((r_ceil, r_ceil), (r_ceil, r_ceil)), mode="constant", constant_values=False)
    near_bg = np.zeros((h, w), dtype=bool)
    for dy in range(-r_ceil, r_ceil + 1):
        dy2 = dy * dy
        y0 = r_ceil + dy
        for dx in range(-r_ceil, r_ceil + 1):
            if dy2 + dx * dx <= r_sq:
                x0 = r_ceil + dx
                near_bg |= bg_pad[y0 : y0 + h, x0 : x0 + w]
    return m & near_bg


def connected_components_4(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """
    4-connected component labeling for a 2D boolean array (equivalent to `scipy.ndimage.label(mask)`).
    Uses `scipy.ndimage.label` when installed, else fast exact pure-NumPy row-span union-find.
    """
    m = np.asarray(mask, dtype=bool)
    h, w = m.shape
    if not m.any():
        return np.zeros((h, w), dtype=np.int32), 0
    try:
        from scipy.ndimage import label as _scipy_label

        lbl, n_comp = _scipy_label(m)
        return lbl.astype(np.int32, copy=False), int(n_comp)
    except ImportError:
        pass

    parent: list[int] = []

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    row_runs: list[list[tuple[int, int, int]]] = []
    prev_runs: list[tuple[int, int, int]] = []
    for y in range(h):
        row = m[y]
        if not row.any():
            row_runs.append([])
            prev_runs = []
            continue
        padded = np.empty(w + 2, dtype=bool)
        padded[0] = False
        padded[1:-1] = row
        padded[-1] = False
        changes = np.flatnonzero(padded[1:] != padded[:-1])
        cur_runs: list[tuple[int, int, int]] = []
        for idx in range(0, len(changes), 2):
            s = int(changes[idx])
            e = int(changes[idx + 1])
            rid = len(parent)
            parent.append(rid)
            cur_runs.append((s, e, rid))
        # Two-pointer overlap sweep against previous row
        i = 0
        j = 0
        n_prev = len(prev_runs)
        n_cur = len(cur_runs)
        while i < n_prev and j < n_cur:
            ps, pe, prid = prev_runs[i]
            cs, ce, crid = cur_runs[j]
            if cs < pe and ps < ce:
                _union(prid, crid)
            if pe < ce:
                i += 1
            else:
                j += 1
        row_runs.append(cur_runs)
        prev_runs = cur_runs

    root_to_id: dict[int, int] = {}
    labels = np.zeros((h, w), dtype=np.int32)
    next_id = 0
    for y, cur_runs in enumerate(row_runs):
        for s, e, rid in cur_runs:
            root = _find(rid)
            cid = root_to_id.get(root)
            if cid is None:
                next_id += 1
                cid = next_id
                root_to_id[root] = cid
            labels[y, s:e] = cid
    return labels, next_id


def decontaminate_semi_alpha_rgb(
    out: np.ndarray,
    opaque_mask: np.ndarray,
    semi_mask: np.ndarray,
    max_passes: int = 8,
) -> None:
    """
    Replace RGB of semi-transparent edge pixels (`semi_mask`) with the nearest opaque
    interior pixel (`opaque_mask`) in-place. Uses `scipy.ndimage` when available,
    otherwise iterative pure-NumPy 8-neighbor RGB propagation.
    """
    if not opaque_mask.any() or not semi_mask.any():
        return
    try:
        from scipy.ndimage import distance_transform_edt

        _, inds = distance_transform_edt(~opaque_mask, return_indices=True)
        out[semi_mask, :3] = out[inds[0][semi_mask], inds[1][semi_mask], :3]
        return
    except ImportError:
        pass

    h, w = opaque_mask.shape
    filled = opaque_mask.copy()
    rgb = out[:, :, :3].copy()
    remaining = semi_mask & (~filled)
    offsets = ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1))
    for _ in range(max_passes):
        if not remaining.any():
            break
        src_pad = np.pad(filled, ((1, 1), (1, 1)), mode="constant", constant_values=False)
        rgb_pad = np.pad(rgb, ((1, 1), (1, 1), (0, 0)), mode="edge")
        newly_filled = np.zeros((h, w), dtype=bool)
        for dy, dx in offsets:
            y0 = 1 + dy
            x0 = 1 + dx
            cand = remaining & (~newly_filled) & src_pad[y0 : y0 + h, x0 : x0 + w]
            if cand.any():
                rgb[cand] = rgb_pad[y0 : y0 + h, x0 : x0 + w][cand]
                newly_filled |= cand
        if not newly_filled.any():
            break
        filled |= newly_filled
        remaining &= ~newly_filled
    out[semi_mask, :3] = rgb[semi_mask]


def clean_borderless_cutout_rgba(
    im: Image.Image,
    *,
    use_rembg: bool = True,
    target_h: Optional[int] = None,
) -> Image.Image:
    """
    Studio-grade borderless character cutout cleanup (Mode 12 & auto-cast):
    1) Strips exterior white/warm-cream sticker halos flood-filled up to the dark ink outline.
    2) Runs `rembg` (`isnet-anime`) foreground segmentation on both contrasting slate (protects
       white sleeves/aprons/socks) and pure white (catches enclosed interior holes between fingers,
       arms, torso, hair, and legs), removing verified flat-white interior background holes.
    3) Performs 1–2px bright-fringe edge erosion and RGB decontamination toward nearest opaque
       interior ink pixel so zero white chunks or halos remain over dark backgrounds.
    Works cleanly with or without `scipy` installed (pure-NumPy/Pillow fallbacks).
    """
    rgba = im.convert("RGBA")
    arr = np.array(rgba)
    h, w = arr.shape[:2]
    r, g, b, a = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2], arr[:, :, 3]
    sat = np.maximum(np.maximum(r, g), b).astype(np.int16) - np.minimum(np.minimum(r, g), b).astype(np.int16)

    # Pre-check foreground mask on contrasting slate so thin ink gaps on white sleeves/socks
    # never allow exterior sticker flood-fill to leak into real clothing.
    rem_a_slate = None
    rem_a_white = None
    sess = None
    if use_rembg:
        try:
            from rembg import remove

            sess = _get_rembg_anime_session()
            bg_slate_orig = Image.new("RGBA", (w, h), (38, 86, 118, 255))
            bg_slate_orig.alpha_composite(rgba)
            buf_so = io.BytesIO()
            bg_slate_orig.convert("RGB").save(buf_so, format="PNG")
            rem_a_slate = np.array(
                Image.open(io.BytesIO(remove(buf_so.getvalue(), session=sess))).convert("RGBA")
            )[:, :, 3]
        except Exception:
            rem_a_slate = None
            sess = None

    # Step 1: Strip exterior white / warm-cream sticker border up to dark ink contour
    white_px = (r >= 242) & (g >= 238) & (b >= 230) & (sat <= 16)
    if rem_a_slate is not None:
        near_orig_bg = within_distance_to_false(a >= 210, 3.8)
        is_ext_white = (a < 210) | (white_px & (near_orig_bg | (rem_a_slate < 150)))
    else:
        is_ext_white = (a < 210) | white_px
    vis = np.zeros((h, w), dtype=bool)
    q: deque = deque()
    for x in range(w):
        for y in (0, h - 1):
            if is_ext_white[y, x] and not vis[y, x]:
                vis[y, x] = True
                q.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if is_ext_white[y, x] and not vis[y, x]:
                vis[y, x] = True
                q.append((y, x))
    while q:
        cy, cx = q.popleft()
        for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
            if 0 <= ny < h and 0 <= nx < w and not vis[ny, nx] and is_ext_white[ny, nx]:
                vis[ny, nx] = True
                q.append((ny, nx))

    out = arr.copy()
    out[vis, 3] = 0

    # Step 2: Foreground alpha-matting + enclosed interior white-hole removal
    if use_rembg and sess is not None:
        try:
            from rembg import remove

            bg_slate = Image.new("RGBA", (w, h), (38, 86, 118, 255))
            bg_slate.alpha_composite(Image.fromarray(out, "RGBA"))
            buf_s = io.BytesIO()
            bg_slate.convert("RGB").save(buf_s, format="PNG")
            rem_a_slate = np.array(Image.open(io.BytesIO(remove(buf_s.getvalue(), session=sess))).convert("RGBA"))[:, :, 3]

            bg_white = Image.new("RGBA", (w, h), (255, 255, 255, 255))
            bg_white.alpha_composite(Image.fromarray(out, "RGBA"))
            buf_w = io.BytesIO()
            bg_white.convert("RGB").save(buf_w, format="PNG")
            rem_a_white = np.array(Image.open(io.BytesIO(remove(buf_w.getvalue(), session=sess))).convert("RGBA"))[:, :, 3]
        except Exception:
            rem_a_slate = None
            rem_a_white = None

    flat_bg_white = (out[:, :, 3] > 180) & (r >= 244) & (g >= 240) & (b >= 232) & (sat <= 16)
    lbl, n_comp = connected_components_4(flat_bg_white)
    for cid in range(1, n_comp + 1):
        comp = lbl == cid
        area = int(comp.sum())
        if area < 6:
            continue
        ys, xs = np.where(comp)
        cy_frac = float(ys.mean()) / float(max(1, h))
        cx_frac = float(xs.mean()) / float(max(1, w))
        # Preserve eye sclera/highlights in upper face
        if cy_frac < 0.30 and 0.24 < cx_frac < 0.76 and area < 900:
            continue
        rgb_vals = arr[comp, :3].astype(np.float32)
        rgb_std = float(rgb_vals.std())
        rgb_mean = float(rgb_vals.mean())
        if rem_a_slate is not None and rem_a_white is not None:
            mean_rem_s = float(rem_a_slate[comp].mean())
            mean_rem_w = float(rem_a_white[comp].mean())
            if mean_rem_s < 160.0 or (mean_rem_w < 130.0 and rgb_std < 3.8 and rgb_mean >= 246.5):
                out[comp, 3] = 0
        else:
            # Pure-NumPy fallback when rembg is absent (e.g. minimal CI):
            # Remove enclosed flat pure-white background holes (RGB >= 250, std <= 2.5)
            # located in mid/lower silhouette gaps (between arms/fingers/legs)
            if rgb_mean >= 249.5 and rgb_std <= 2.5 and 0.20 <= cy_frac <= 0.85 and area <= int(h * w * 0.08):
                out[comp, 3] = 0

    if rem_a_slate is not None:
        out[(rem_a_slate < 30) & (r >= 220) & (g >= 215) & (b >= 205) & (sat <= 24), 3] = 0

    # Step 3: 1–2px bright-white edge erosion + RGB decontamination
    fg = out[:, :, 3] > 128
    if fg.any():
        near_bg = within_distance_to_false(fg, 2.2)
        fringe_white = near_bg & (r >= 205) & (g >= 198) & (b >= 188) & (sat <= 28)
        out[fringe_white, 3] = 0

    fg2 = out[:, :, 3] > 180
    if fg2.any():
        semi = (out[:, :, 3] > 0) & (out[:, :, 3] <= 180)
        if semi.any():
            out[semi & (out[:, :, 3] < 45), 3] = 0
            rem_semi = (out[:, :, 3] >= 45) & (out[:, :, 3] <= 180)
            if rem_semi.any():
                decontaminate_semi_alpha_rgb(out, fg2, rem_semi)

    cleaned = Image.fromarray(out, "RGBA")
    bbox = cleaned.getbbox()
    if bbox:
        pad = 6
        x0 = max(0, bbox[0] - pad)
        y0 = max(0, bbox[1] - pad)
        x1 = min(cleaned.width, bbox[2] + pad)
        y1 = min(cleaned.height, bbox[3] + pad)
        cleaned = cleaned.crop((x0, y0, x1, y1))
        # Ensure 1px fully transparent safety margin on all 4 corners
        if cleaned.getpixel((0, 0))[3] > 0 or cleaned.getpixel((cleaned.width - 1, 0))[3] > 0:
            padded = Image.new("RGBA", (cleaned.width + 8, cleaned.height + 8), (0, 0, 0, 0))
            padded.paste(cleaned, (4, 4), cleaned)
            cleaned = padded
    if target_h and target_h > 0 and cleaned.height > 0:
        tw = max(2, int(round(cleaned.width * (int(target_h) / float(cleaned.height)))))
        cleaned = cleaned.resize((tw, int(target_h)), Image.Resampling.LANCZOS)
    return cleaned


def build_studio_sticker(cut_rgba: Image.Image, target_h: int = 560, border_px: float = 8.0) -> Image.Image:
    """สร้างขอบสติกเกอร์ขาวมนเรียบคมกริบด้วย 2x Supersampling + Exact Euclidean Distance Transform"""
    arr = np.array(cut_rgba.convert("RGBA"))
    a = arr[:, :, 3].astype(np.float32)
    a = np.clip((a - 20.0) / (232.0 - 20.0), 0.0, 1.0) * 255.0
    arr[:, :, 3] = a.astype(np.uint8)
    cut = Image.fromarray(arr, "RGBA")
    bbox = cut.getbbox()
    if bbox:
        cut = cut.crop(bbox)

    work_h = target_h * 2
    work_w = max(2, int(round(cut.width * (work_h / max(1, cut.height)))))
    cut_2x = cut.resize((work_w, work_h), Image.Resampling.LANCZOS)

    b2x = border_px * 2.0
    pad = int(b2x) + 34
    canvas = Image.new("RGBA", (work_w + pad * 2, work_h + pad * 2), (0, 0, 0, 0))
    canvas.paste(cut_2x, (pad, pad), cut_2x)

    c_arr = np.array(canvas)
    fg_mask = c_arr[:, :, 3] >= 120
    dist = exact_edt_2d(fg_mask)

    aa = 2.6
    border_alpha = np.clip((b2x + aa * 0.5 - dist) / aa, 0.0, 1.0)
    shadow_alpha = np.clip((b2x + 11.0 - dist) / 13.0, 0.0, 1.0) * 0.22

    H, W = fg_mask.shape
    shadow_layer = np.zeros((H, W, 4), dtype=np.uint8)
    shadow_layer[:, :, :3] = (18, 22, 32)
    shadow_layer[:, :, 3] = np.round(shadow_alpha * 255.0).astype(np.uint8)

    border_layer = np.zeros((H, W, 4), dtype=np.uint8)
    border_layer[:, :, :3] = (255, 255, 255)
    border_layer[:, :, 3] = np.round(border_alpha * 255.0).astype(np.uint8)

    comp = Image.alpha_composite(Image.fromarray(shadow_layer, "RGBA"), Image.fromarray(border_layer, "RGBA"))
    comp = Image.alpha_composite(comp, canvas)
    return comp.resize((comp.width // 2, comp.height // 2), Image.Resampling.LANCZOS)


def die_cut_to_sticker(raw_bytes: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
    arr = np.array(im)
    corners = np.array([arr[0, 0, :3], arr[0, -1, :3], arr[-1, 0, :3], arr[-1, -1, :3]])
    is_pure_white_bg = bool(np.all(corners > 240))

    if is_pure_white_bg:
        cut = strip_exterior_white_to_ink(im, white_thresh=236)
        print("✂️ ไดคัทพื้นหลังขาวคมกริบด้วย Ink-Boundary + Studio EDT 2x!", flush=True)
    else:
        try:
            from rembg import new_session, remove
            sess = new_session("isnet-anime")
            cut = Image.open(io.BytesIO(remove(raw_bytes, session=sess, alpha_matting=True))).convert("RGBA")
            print("✂️ ไดคัทด้วย rembg (isnet-anime + alpha_matting) + Studio EDT 2x!", flush=True)
        except Exception as e:
            print(f"ℹ️ Fallback Flood-Fill ({str(e)[:60]})", flush=True)
            cut = strip_exterior_white_to_ink(im, white_thresh=232)

    return build_studio_sticker(cut, target_h=560, border_px=8.0)


def _sync_gas_diecut_ready(frame_name: str):
    gas_url = os.environ.get("DHARMA_GAS_URL", "").strip()
    if not gas_url:
        return
    try:
        requests.post(gas_url, json={"action": "mark_char_status", "frame_name": frame_name, "status": "DIECUT_READY"}, timeout=20)
    except Exception as e:
        print(f"⚠️ GAS sync skipped: {e}", flush=True)


def _notify_telegram(png_path: Path):
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    cid = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not tok or not cid:
        return
    try:
        with open(png_path, "rb") as f:
            requests.post(
                f"https://api.telegram.org/bot{tok}/sendDocument",
                data={"chat_id": cid, "caption": f"✂️ ไดคัทคมระดับสตูดิโอเสร็จแล้ว: assets/sprites/m07/{png_path.name}"},
                files={"document": (png_path.name, f, "image/png")},
                timeout=30,
            )
    except Exception as e:
        print(f"⚠️ Telegram notify skipped: {e}", flush=True)


def main():
    files = sorted(p for p in RAW_DIR.iterdir() if p.is_file() and p.suffix.lower() in VALID_EXTS)
    if not files:
        print("ℹ️ ไม่มีไฟล์รูปใหม่ใน assets/characters_raw/", flush=True)
        return

    processed = 0
    for src in files:
        safe_stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", src.stem.strip().lower()).strip("_") or "char"
        dst = OUT_DIR / f"{safe_stem}.png"
        print(f"🎨 กำลังไดคัทคม (Studio EDT 2x) {src.name} -> {dst} ...", flush=True)
        sticker = die_cut_to_sticker(src.read_bytes())
        sticker.save(dst, "PNG", optimize=True)
        src.unlink(missing_ok=True)
        print(f"💾 บันทึก {dst} ({sticker.size[0]}x{sticker.size[1]}) เรียบร้อย!", flush=True)
        _sync_gas_diecut_ready(safe_stem)
        _notify_telegram(dst)
        processed += 1

    print(f"🏁 ไดคัทสำเร็จทั้งหมด {processed} ตัวละคร!", flush=True)


if __name__ == "__main__":
    main()
