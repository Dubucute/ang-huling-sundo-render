#!/usr/bin/env python3
"""Hybrid MP4 renderer (based on official kit render_mp4.py for version8_kit.html).

Uses headless Chromium (Playwright) at exact 1080x1920 and renders frames via
window.seek(t). Pauses the kit's requestAnimationFrame loop during offline capture
so each frame is rendered once (no GPU backlog / screenshot timeouts), then
encodes H.264 MP4 with synced narrator (100%) and BGM (--bgm-vol, default 0.40).
"""
import argparse
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path


def probe_duration(path: str) -> float:
    out = subprocess.check_output(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            path,
        ],
        text=True,
    ).strip()
    return float(out)


def capture_with_playwright(html_url: str, frames_dir: str, W: int, H: int, fps: int, total: int):
    from playwright.sync_api import sync_playwright
    t0 = time.time()
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
                "--ignore-gpu-blocklist",
                "--allow-file-access-from-files",
            ],
        )
        page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        page.add_init_script("window.requestAnimationFrame = function(){ return 0; };")
        page.on("pageerror", lambda e: print(f"  [pageerror] {e}", flush=True))
        page.goto(html_url, wait_until="networkidle", timeout=120000)
        page.wait_for_function("typeof window.seek === 'function'", timeout=60000)
        page.evaluate("""() => {
          const h = document.getElementById('hud'); if (h) h.style.display = 'none';
          const ap = document.getElementById('audio-panel'); if (ap) ap.style.display = 'none';
          const sw = document.getElementById('stage-wrap');
          if (sw) { sw.style.width = '100vw'; sw.style.height = '100vh'; sw.style.borderRadius = '0'; sw.style.boxShadow = 'none'; }
          window.dispatchEvent(new Event('resize'));
        }""")
        page.wait_for_timeout(600)
        for f in range(total):
            t = f / fps
            page.evaluate("(sec) => window.seek(sec)", t)
            page.screenshot(path=os.path.join(frames_dir, f"f{f:04d}.jpg"), type="jpeg", quality=92, timeout=120000)
            if f % (fps * 5) == 0 or f == total - 1:
                el = time.time() - t0
                done = f + 1
                rate = done / max(el, 0.01)
                eta_min = ((total - done) / max(rate, 1e-4)) / 60.0
                print(f"  frame {done}/{total} (t={t:.1f}s) elapsed={el/60:.1f}m eta={eta_min:.1f}m", flush=True)
        browser.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("html", help="Path to final HTML based on version8_kit.html")
    ap.add_argument("--narrator", default=None)
    ap.add_argument("--bgm", default=None)
    ap.add_argument("--bgm-vol", type=float, default=0.40)
    ap.add_argument("--width", type=int, default=1080)
    ap.add_argument("--height", type=int, default=1920)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--duration", type=float, default=None)
    ap.add_argument("--out", default="story_short.mp4")
    args = ap.parse_args()

    html_url = Path(args.html).resolve().as_uri()
    duration = args.duration
    if duration is None and args.narrator:
        duration = probe_duration(args.narrator)
    if duration is None:
        duration = 86.33

    total_frames = max(1, int(round(duration * args.fps)))
    frames_dir = tempfile.mkdtemp(prefix="kit_v8_frames_")
    print(f"Hybrid render: {total_frames} frames ({duration:.2f}s @ {args.fps} fps, {args.width}x{args.height}) -> {args.out}", flush=True)

    try:
        capture_with_playwright(html_url, frames_dir, args.width, args.height, args.fps, total_frames)

        cmd = ["ffmpeg", "-y", "-framerate", str(args.fps), "-i", os.path.join(frames_dir, "f%04d.jpg")]
        if args.narrator and args.bgm:
            cmd += [
                "-i", args.narrator,
                "-stream_loop", "-1", "-i", args.bgm,
                "-filter_complex", f"[2:a]volume={args.bgm_vol:.2f}[bg];[1:a][bg]amix=inputs=2:duration=first[a]",
                "-map", "0:v", "-map", "[a]", "-c:a", "aac", "-shortest",
            ]
        elif args.narrator:
            cmd += ["-i", args.narrator, "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-shortest"]
        elif args.bgm:
            cmd += [
                "-stream_loop", "-1", "-i", args.bgm,
                "-filter_complex", f"[1:a]volume={args.bgm_vol:.2f}[a]",
                "-map", "0:v", "-map", "[a]", "-c:a", "aac", "-shortest",
            ]
        cmd += ["-c:v", "libx264", "-crf", "17", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-t", f"{duration:.3f}", args.out]
        subprocess.check_call(cmd)
        print(f"Done! Saved {args.out}", flush=True)
    finally:
        shutil.rmtree(frames_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
