#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compile many same-profile .mp4 episodes of ONE channel into a long-form video
using FFmpeg concat `-c copy` (no re-encode) + YouTube chapters.txt.

Pure helpers (offline-testable): probe_stream_profile, filter_compatible_clips,
format_chapter_timestamp, build_chapters_text.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HISTORY_PATH = Path("episodes/compilation_history.json")
PROFILE_KEYS = ("vcodec", "width", "height", "fps", "acodec", "sample_rate")


def _fps(rate: str) -> float:
    try:
        n, _, d = str(rate).partition("/")
        return round(float(n) / float(d or 1), 2) if float(d or 1) else 0.0
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe_stream_profile(path) -> dict | None:
    """ffprobe a file -> {vcodec,width,height,fps,acodec,sample_rate,duration} or None."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_type,codec_name,width,height,avg_frame_rate,sample_rate:format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60)
        j = json.loads(r.stdout or "{}")
    except Exception:
        return None
    return parse_probe_json(j)


def parse_probe_json(j: dict) -> dict | None:
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in j.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not v or not a:
        return None
    try:
        dur = float((j.get("format") or {}).get("duration") or 0)
    except ValueError:
        dur = 0.0
    return {
        "vcodec": v.get("codec_name"), "width": v.get("width"), "height": v.get("height"),
        "fps": _fps(v.get("avg_frame_rate", "0/1")),
        "acodec": a.get("codec_name"), "sample_rate": str(a.get("sample_rate")),
        "duration": dur,
    }


def _sig(profile: dict) -> tuple:
    return tuple(profile.get(k) for k in PROFILE_KEYS)


def filter_compatible_clips(clips: list[tuple[str, dict | None]]) -> tuple[list[tuple[str, dict]], list[str]]:
    """clips: [(name, profile)] in order. Keep only clips matching the primary
    (first valid, tie -> most common) profile. Returns (kept, skipped_names)."""
    valid = [(n, p) for n, p in clips if p]
    skipped = [n for n, p in clips if not p]
    if not valid:
        return [], skipped
    counts: dict[tuple, int] = {}
    for _, p in valid:
        counts[_sig(p)] = counts.get(_sig(p), 0) + 1
    best = max(counts.values())
    primary = next(_sig(p) for _, p in valid if counts[_sig(p)] == best)
    kept = []
    for n, p in valid:
        if _sig(p) == primary:
            kept.append((n, p))
        else:
            print(f"⚠️ ข้าม {n}: stream profile ไม่ตรง {_sig(p)} != {primary}", flush=True)
            skipped.append(n)
    return kept, skipped


def format_chapter_timestamp(seconds: float) -> str:
    s = max(0, int(round(float(seconds))))
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def build_chapters_text(items: list[tuple[str, float]]) -> str:
    """items: [(title, duration_s)] -> 'HH:MM:SS Title' lines, cumulative offsets."""
    lines, t = [], 0.0
    for title, dur in items:
        lines.append(f"{format_chapter_timestamp(t)} {title}")
        t += float(dur)
    return "\n".join(lines) + "\n"


def load_history(path: Path = HISTORY_PATH) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    d.setdefault("compiled", {})
    return d


def title_of(path: Path) -> str:
    return re.sub(r"[_]+", " ", path.stem).strip()


def _natural_key(p: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]


def download_from_drive(channel_folder: str, dest: Path, limit: int) -> None:
    """Optional: pull MP4s via the GAS web app (DHARMA_GAS_URL). Requires the GAS to
    implement actions `list_videos` {subfolder} and `get_video` {file_id}; otherwise no-op."""
    import time
    import requests
    url = os.environ.get("DHARMA_GAS_URL", "").strip()
    if not url:
        print("ℹ️ ไม่มี DHARMA_GAS_URL -> ข้ามดาวน์โหลดจาก Drive", flush=True)
        return
    headers = {"User-Agent": "AnimeStudioFactory/14.1"}
    retry_codes = {408, 429, 500, 502, 503, 504}

    def _gas_post_json(payload: dict, timeout: int) -> dict:
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
                if resp.status_code == 200:
                    return resp.json()
                if resp.status_code in retry_codes and attempt < 2:
                    time.sleep(1.5 * (2 ** attempt))
                    continue
                raise RuntimeError(f"GAS HTTP {resp.status_code}")
            except Exception as ex:
                last_err = ex
                if attempt < 2:
                    time.sleep(1.5 * (2 ** attempt))
                    continue
                raise
        raise last_err or RuntimeError("GAS request failed")

    dest.mkdir(parents=True, exist_ok=True)
    try:
        r = _gas_post_json({"action": "list_videos", "subfolder": channel_folder}, timeout=60)
        files = r.get("files") or []
    except Exception as e:
        print(f"⚠️ list_videos ล้มเหลว: {str(e)[:100]}", flush=True)
        return
    for f in files[:limit]:
        try:
            g = _gas_post_json({"action": "get_video", "file_id": f.get("id")}, timeout=300)
            (dest / f["name"]).write_bytes(base64.b64decode(g["base64"]))
        except Exception as e:
            print(f"⚠️ ดาวน์โหลด {f.get('name')} ไม่สำเร็จ: {str(e)[:100]}", flush=True)


def _write_chapters_srt(kept: list[tuple[str, dict]], srt_path: Path) -> Path:
    import segment_cache as _sc

    lines: list[str] = []
    t = 0.0
    for idx, (name, prof) in enumerate(kept, start=1):
        dur = max(0.5, float(prof.get("duration") or 1.0))
        st = _sc.format_srt_timestamp(t)
        en = _sc.format_srt_timestamp(t + dur)
        lines.append(f"{idx}\n{st} --> {en}\n{title_of(Path(name))}")
        t += dur
    srt_path.parent.mkdir(parents=True, exist_ok=True)
    srt_path.write_text("\n\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return srt_path


def save_compilation_segment_cache(
    kept: list[tuple[str, dict]],
    indir: Path,
    *,
    code: str,
    title: str,
    width: int,
    height: int,
    fps: int,
    cache_root: Path | None = None,
) -> Path | None:
    """Persist lightweight chapter manifest/cache for Mode 92 without failing compilation."""
    if not kept:
        return None
    try:
        scripts_dir = str(Path(__file__).resolve().parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import segment_cache as _sc
        import thai_tts_normalizer as _norm

        root = cache_root if cache_root is not None else _sc.DEFAULT_CACHE_ROOT
        seg_work = Path(root) / "_ch_tmp"
        seg_work.mkdir(parents=True, exist_ok=True)
        segs: list[dict] = []
        t = 0.0
        for idx, (name, prof) in enumerate(kept, start=1):
            ch_title = title_of(Path(name))
            try:
                tts_t = _norm.normalize_for_tts(ch_title, mode="DHARMA")
            except Exception:
                tts_t = ch_title
            dur = max(0.05, float(prof.get("duration") or 1.0))
            src_clip = indir / name
            audio_p = ""
            img_p = ""
            if src_clip.is_file():
                wav_cand = seg_work / f"ch_{idx:03d}.wav"
                img_cand = seg_work / f"ch_{idx:03d}.jpg"
                try:
                    ra = subprocess.run(
                        ["ffmpeg", "-y", "-v", "error", "-i", str(src_clip), "-vn", "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(wav_cand)],
                        capture_output=True, text=True, timeout=60,
                    )
                    if ra.returncode == 0 and wav_cand.is_file() and wav_cand.stat().st_size > 0:
                        audio_p = str(wav_cand)
                except Exception:
                    pass
                try:
                    ri = subprocess.run(
                        ["ffmpeg", "-y", "-v", "error", "-ss", "0.5", "-i", str(src_clip), "-frames:v", "1", "-q:v", "3", str(img_cand)],
                        capture_output=True, text=True, timeout=30,
                    )
                    if ri.returncode == 0 and img_cand.is_file() and img_cand.stat().st_size > 0:
                        img_p = str(img_cand)
                except Exception:
                    pass
            segs.append(
                {
                    "line_id": idx,
                    "text_display": ch_title,
                    "text_tts": tts_t,
                    "audio_path": audio_p,
                    "scene_image_path": img_p,
                    "start_sec": round(t, 3),
                    "end_sec": round(t + dur, 3),
                }
            )
            t += dur
        _sc.save_segment_cache(
            root,
            mode="92",
            episode_id=code,
            segments=segs,
            title=title,
            aspect_ratio="16:9",
            width=int(width or 1280),
            height=int(height or 720),
            fps=int(fps or 24),
        )
        return Path(root)
    except Exception as ex:
        print(f"⚠️ [Mode 92 SegmentCache] ข้ามชั่วคราว: {str(ex)[:120]}", flush=True)
        return None


def run_compilation_post_production(
    out_mp4: Path,
    *,
    code: str,
    title: str,
    kept: list[tuple[str, dict]],
    indir: Path,
    outdir: Path,
    chapters_path: Path,
    channel: str = "",
) -> dict:
    """Run Mode 92 post-production (16:9 Intro/Outro + silence safeguard, -14 LUFS Zero-Drone, QC, Thumb, SEO)."""
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import production_delivery as _pd
        import segment_cache as _sc

        if not _pd.is_production_suite_enabled("92"):
            return {"enabled": False, "mode": "92"}
        safe_ep = _sc.safe_episode_slug(code)
        srt_p = _write_chapters_srt(kept, outdir / f"{safe_ep}.srt")
        first_prof = kept[0][1] if kept else {}
        save_compilation_segment_cache(
            kept,
            indir,
            code=code,
            title=title,
            width=int(first_prof.get("width") or 1280),
            height=int(first_prof.get("height") or 720),
            fps=int(round(float(first_prof.get("fps") or 24))),
        )
        return _pd.run_delivery_production_suite(
            out_mp4,
            mode="92",
            episode_id=code,
            title=title,
            aspect_ratio="16:9",
            srt_path=srt_p,
            script_path=chapters_path if chapters_path.is_file() else None,
            reference=channel,
            already_has_bgm=True,
        )
    except Exception as ex:
        print(f"⚠️ [Mode 92 ProdSuite] ข้ามชั่วคราว (ไม่ให้รวมคลิปพัง): {str(ex)[:140]}", flush=True)
        return {"enabled": False, "error": str(ex)[:140]}


def _export_safe_ep_env(code: str) -> None:
    gh_env = os.environ.get("GITHUB_ENV", "").strip()
    if not gh_env:
        return
    try:
        safe_ep = re.sub(r"[^A-Za-z0-9._-]+", "_", str(code or "compilation")).strip("_.") or "compilation"
        with open(gh_env, "a", encoding="utf-8") as f:
            f.write(f"SAFE_EP={safe_ep}\n")
    except OSError:
        pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input-dir", default="compile_input")
    ap.add_argument("--channel", default=os.environ.get("CHANNEL_FOLDER", ""))
    ap.add_argument("--min-clips", type=int, default=5)
    ap.add_argument("--max-clips", type=int, default=10)
    ap.add_argument("--title", default="")
    ap.add_argument("--out-dir", default="compile_out")
    ap.add_argument("--history", default=str(HISTORY_PATH))
    ap.add_argument("--drive", action="store_true", help="download MP4s from Drive first")
    ap.add_argument("--no-post-prod", action="store_true", help="skip Mode 92 post-production suite")
    a = ap.parse_args(argv)

    indir, outdir, hist_p = Path(a.input_dir), Path(a.out_dir), Path(a.history)
    if a.drive:
        download_from_drive(a.channel, indir, a.max_clips * 3)
    hist = load_history(hist_p)
    done = hist["compiled"]
    cands = [p for p in sorted(indir.glob("*.mp4"), key=_natural_key) if p.name not in done]
    probed = [(p.name, probe_stream_profile(p)) for p in cands]
    kept, skipped = filter_compatible_clips(probed)
    kept = kept[: a.max_clips]
    if len(kept) < a.min_clips:
        print(f"ℹ️ คลิปเข้ากันได้ {len(kept)} < min {a.min_clips} -> ยังไม่รวม (skipped={skipped})", flush=True)
        return 0
    outdir.mkdir(parents=True, exist_ok=True)
    listf = outdir / "concat.txt"
    listf.write_text("".join(f"file '{(indir / n).resolve().as_posix()}'\n" for n, _ in kept), encoding="utf-8")
    chapters_p = outdir / "chapters.txt"
    chapters_p.write_text(
        build_chapters_text([(title_of(Path(n)), p["duration"]) for n, p in kept]), encoding="utf-8")
    out_mp4 = outdir / "compilation.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listf),
                    "-c", "copy", "-movflags", "+faststart", str(out_mp4)], check=True)
    title = a.title or f"{a.channel or 'Channel'} Compilation"
    (outdir / "title.txt").write_text(title, encoding="utf-8")
    code = re.sub(r"\W+", "_", title)[:60] or "compilation"
    _export_safe_ep_env(code)

    prod_bundle: dict = {}
    if not a.no_post_prod:
        prod_bundle = run_compilation_post_production(
            out_mp4,
            code=code,
            title=title,
            kept=kept,
            indir=indir,
            outdir=outdir,
            chapters_path=chapters_p,
            channel=a.channel,
        )

    if os.environ.get("DHARMA_GAS_URL", "").strip():
        os.environ["DRIVE_SUBFOLDER"] = a.channel or os.environ.get("DRIVE_SUBFOLDER", "")
        from dharma_drive_sync import upload_mp4_to_drive
        if not upload_mp4_to_drive(code, out_mp4):
            print("❌ อัปโหลด compilation ไม่สำเร็จ -> ไม่บันทึกประวัติ", flush=True)
            return 1
        if prod_bundle and prod_bundle.get("enabled"):
            try:
                import production_delivery as _pd

                _pd.deliver_companions_to_drive(code, prod_bundle, story_mode="AUTO_COMPILATION")
            except Exception as _cd_ex:
                print(f"⚠️ [Mode 92 Companion Drive] ข้ามชั่วคราว: {str(_cd_ex)[:120]}", flush=True)

    yt_tok = os.environ.get("TG_YOUTUBE_BOT_TOKEN", "").strip()
    yt_chat = os.environ.get("TG_YOUTUBE_CHAT_ID", "").strip()
    main_tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    main_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    tg_tok, tg_chat = (yt_tok, yt_chat) if (yt_tok and yt_chat) else (main_tok, main_chat)
    if prod_bundle and prod_bundle.get("enabled") and tg_tok and tg_chat:
        try:
            import production_delivery as _pd

            _pd.deliver_companions_to_telegram(
                code,
                prod_bundle,
                bot_token=tg_tok,
                chat_id=tg_chat,
                channel_label="Mode 92 Compilation",
                title=title,
            )
        except Exception as _ct_ex:
            print(f"⚠️ [Mode 92 Companion Telegram] ข้ามชั่วคราว: {str(_ct_ex)[:120]}", flush=True)

    for n, p in kept:
        done[n] = {"title": title, "duration": p["duration"]}
    hist_p.write_text(json.dumps(hist, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"✅ รวม {len(kept)} คลิป -> {out_mp4}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
