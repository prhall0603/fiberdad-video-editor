#!/usr/bin/env python3
"""
The Fiber Dad - Short-Form Video Editor
Watches NAS input folder, auto-captions with Whisper,
adds TikTok-style animated captions + branding, exports to finished folder.

Usage:
    python3 video_editor.py                    # process all pending videos
    python3 video_editor.py --watch            # continuous watch mode
    python3 video_editor.py --file video.mp4   # process a single file
    python3 video_editor.py --model small      # use larger Whisper model

Requirements:
    sudo apt install ffmpeg
    pip3 install openai-whisper Pillow numpy tqdm
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


# ── Config ───────────────────────────────────────────────────────────────────

CONFIG_FILE = Path(__file__).parent / "config.json"

def load_config() -> dict:
    with open(CONFIG_FILE) as f:
        cfg = json.load(f)
    # Prefer stable CIFS mount over GVFS if it exists
    for key, stable_key in [("nas_input_folder", "nas_stable_input"),
                             ("nas_output_folder", "nas_stable_output")]:
        stable = cfg.get(stable_key)
        if stable and Path(stable).exists():
            cfg[key] = stable
    return cfg


# ── Dependency checks ─────────────────────────────────────────────────────────

def check_deps():
    errors = []
    if not shutil.which("ffmpeg"):
        errors.append("ffmpeg not found — run: sudo apt install ffmpeg")
    if not shutil.which("ffprobe"):
        errors.append("ffprobe not found — run: sudo apt install ffmpeg")
    try:
        import whisper  # noqa: F401
    except ImportError:
        errors.append("whisper not found — run: pip3 install openai-whisper")
    if errors:
        print("\n[ERROR] Missing dependencies:")
        for e in errors:
            print(f"  • {e}")
        sys.exit(1)


# ── Video probe ───────────────────────────────────────────────────────────────

def probe_video(path: Path) -> dict:
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json",
         "-show_streams", "-show_format", str(path)],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {result.stderr}")
    return json.loads(result.stdout)


def get_video_dimensions(path: Path) -> tuple[int, int, float]:
    info = probe_video(path)
    for s in info["streams"]:
        if s.get("codec_type") == "video":
            w = int(s.get("width", 1080))
            h = int(s.get("height", 1920))
            fps_str = s.get("r_frame_rate", "30/1")
            num, den = fps_str.split("/")
            fps = float(num) / float(den)
            return w, h, fps
    return 1080, 1920, 30.0


# ── Whisper transcription ─────────────────────────────────────────────────────

def transcribe(video_path: Path, cfg: dict) -> list[dict]:
    """
    Returns list of word-level dicts:
    [{"word": "Hello", "start": 0.12, "end": 0.45}, ...]
    """
    import whisper

    wcfg = cfg["whisper"]
    model_name = wcfg.get("model", "base")

    print(f"  [whisper] Loading model '{model_name}'...")
    model = whisper.load_model(model_name)

    print(f"  [whisper] Transcribing {video_path.name}...")
    result = model.transcribe(
        str(video_path),
        language=wcfg.get("language", "en"),
        word_timestamps=True,
        verbose=False,
    )

    words = []
    for seg in result.get("segments", []):
        for w in seg.get("words", []):
            text = w["word"].strip()
            if text:
                words.append({
                    "word": text,
                    "start": round(w["start"], 3),
                    "end": round(w["end"], 3),
                })

    print(f"  [whisper] Got {len(words)} words")
    return words


# ── ASS subtitle builder ──────────────────────────────────────────────────────

def build_ass(words: list[dict], cfg: dict, width: int, height: int) -> str:
    """
    Builds an Advanced SubStation Alpha (.ass) subtitle file.
    Groups words into short phrases, highlights the current spoken word.
    """
    sc = cfg["caption_style"]
    font = sc.get("font", "Arial")
    font_size = sc.get("font_size", 68)
    bold = 1 if sc.get("font_bold", True) else 0
    max_per_line = sc.get("max_words_per_line", 4)
    all_caps = sc.get("all_caps", True)

    # Colors in ASS are &H BB GG RR  (reverse of HTML, alpha prefix)
    def hex_to_ass(hexcolor: str, alpha: int = 0) -> str:
        h = hexcolor.lstrip("#")
        r, g, b = h[0:2], h[2:4], h[4:6]
        return f"&H{alpha:02X}{b}{g}{r}"

    text_ass = hex_to_ass(sc.get("text_color_hex", "#FFFFFF"))
    outline_ass = hex_to_ass(sc.get("outline_color", "#000000"))
    highlight_ass = hex_to_ass(sc.get("highlight_color", "#FFE500"))
    shadow_ass = hex_to_ass("#000000", alpha=0x80)

    # Vertical position: bottom third
    margin_v = int(height * 0.25)

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},{font_size},{text_ass},{text_ass},{outline_ass},{shadow_ass},{bold},0,0,0,100,100,0,0,1,{sc.get("outline_width", 4)},2,2,30,30,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    def ts(seconds: float) -> str:
        h = int(seconds // 3600)
        m = int((seconds % 3600) // 60)
        s = seconds % 60
        return f"{h:d}:{m:02d}:{s:05.2f}"

    # Group words into chunks of max_per_line
    lines_out = []
    i = 0
    while i < len(words):
        chunk = words[i:i + max_per_line]
        chunk_start = chunk[0]["start"]
        chunk_end = chunk[-1]["end"]

        # For each word in the chunk, emit one event where that word is highlighted
        for j, active_word in enumerate(chunk):
            seg_start = active_word["start"]
            seg_end = active_word["end"]
            if seg_end <= seg_start:
                seg_end = seg_start + 0.1

            parts = []
            for k, w in enumerate(chunk):
                word_text = w["word"].upper() if all_caps else w["word"]
                if k == j:
                    # highlighted word
                    parts.append(
                        f"{{\\c{highlight_ass}\\3c{outline_ass}}}{word_text}{{\\c{text_ass}\\3c{outline_ass}}}"
                    )
                else:
                    parts.append(word_text)

            line_text = " ".join(parts)
            lines_out.append(
                f"Dialogue: 0,{ts(seg_start)},{ts(seg_end)},Default,,0,0,0,,{line_text}"
            )

        i += max_per_line

    return header + "\n".join(lines_out) + "\n"


# ── Logo / branding overlay ───────────────────────────────────────────────────

def get_logo_filter(cfg: dict, vid_w: int, vid_h: int) -> str | None:
    """Returns an ffmpeg overlay filter string for the logo, or None if no logo."""
    logo_path = Path(__file__).parent / cfg["brand"].get("logo_path", "assets/logo.gif")
    if not logo_path.exists():
        return None

    logo_size = int(vid_w * 0.25)  # logo = 25% of video width
    pad = int(vid_w * 0.03)
    x = vid_w - logo_size - pad
    y = pad

    # Scale logo, handle GIF animation (use first frame for static overlay)
    return (
        f"[1:v]scale={logo_size}:-1[logo];"
        f"[base][logo]overlay={x}:{y}:shortest=1"
    )


# ── Outro frame builder ───────────────────────────────────────────────────────

def build_outro_frame(cfg: dict, width: int, height: int, tmp_dir: str) -> Path | None:
    """Creates a PNG outro card using Pillow and returns its path."""
    outro_cfg = cfg.get("outro", {})
    if not outro_cfg.get("enabled", False):
        return None

    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None

    img = Image.new("RGB", (width, height), color="#0A0A1A")
    draw = ImageDraw.Draw(img)

    brand = cfg["brand"]
    primary = brand.get("primary_color", "#00AAFF")

    # Center cross-hair lines
    draw.line([(0, height // 2), (width, height // 2)], fill=primary, width=4)
    draw.line([(width // 2, 0), (width // 2, height)], fill=primary, width=2)

    # Try to load font
    try:
        font_large = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 90)
        font_med = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 55)
        font_small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 40)
    except Exception:
        font_large = font_med = font_small = ImageFont.load_default()

    # Brand name
    name = brand.get("name", "The Fiber Dad").upper()
    bbox = draw.textbbox((0, 0), name, font=font_large)
    tw = bbox[2] - bbox[0]
    draw.text(((width - tw) // 2, height // 2 - 180), name, font=font_large, fill=primary)

    # Website
    website = brand.get("website", "thefiberdad.com")
    bbox2 = draw.textbbox((0, 0), website, font=font_med)
    tw2 = bbox2[2] - bbox2[0]
    draw.text(((width - tw2) // 2, height // 2 - 60), website, font=font_med, fill="#FFFFFF")

    # CTA
    cta = outro_cfg.get("cta", "Follow for more tips!")
    bbox3 = draw.textbbox((0, 0), cta, font=font_small)
    tw3 = bbox3[2] - bbox3[0]
    draw.text(((width - tw3) // 2, height // 2 + 80), cta, font=font_small, fill="#AAAAAA")

    outro_path = Path(tmp_dir) / "outro.png"
    img.save(outro_path)
    return outro_path


# ── Core processing pipeline ──────────────────────────────────────────────────

def process_video(input_path: Path, output_path: Path, cfg: dict):
    """Full pipeline: transcribe → subtitle → composite → output."""

    print(f"\n{'='*60}")
    print(f"  Processing: {input_path.name}")
    print(f"  Output:     {output_path.name}")
    print(f"{'='*60}")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)

        # 1. Probe source
        src_w, src_h, src_fps = get_video_dimensions(input_path)
        print(f"  Source: {src_w}x{src_h} @ {src_fps:.2f}fps")

        out_cfg = cfg["output"]
        target_w = out_cfg.get("width", 1080)
        target_h = out_cfg.get("height", 1920)

        # 2. Transcribe
        words = transcribe(input_path, cfg)

        # 3. Build ASS subtitles
        ass_path = tmp_path / "captions.ass"
        ass_content = build_ass(words, cfg, target_w, target_h)
        ass_path.write_text(ass_content, encoding="utf-8")
        print(f"  [captions] Written {ass_path}")

        # 4. Build ffmpeg filter chain
        inputs = ["-i", str(input_path)]

        logo_path = Path(__file__).parent / cfg["brand"].get("logo_path", "assets/logo.gif")
        has_logo = logo_path.exists()
        if has_logo:
            # -ignore_loop only needed for animated GIFs
            if logo_path.suffix.lower() == ".gif":
                inputs += ["-ignore_loop", "0", "-i", str(logo_path)]
            else:
                inputs += ["-i", str(logo_path)]

        # Determine crop for 9:16
        is_portrait = src_h > src_w
        if is_portrait:
            # Already portrait — just scale
            vf_scale = f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2:black"
        else:
            # Landscape — crop center to 9:16
            crop_w = int(src_h * 9 / 16)
            crop_x = max(0, (src_w - crop_w) // 2)
            vf_scale = (
                f"crop={crop_w}:{src_h}:{crop_x}:0,"
                f"scale={target_w}:{target_h}"
            )

        # Subtitle filter — escape path for ffmpeg filter_complex
        ass_escaped = str(ass_path).replace("\\", "\\\\").replace(":", "\\:")
        vf_subs = f"ass={ass_escaped}"

        # Logo overlay
        logo_size = int(target_w * 0.22)
        pad = int(target_w * 0.03)
        lx = target_w - logo_size - pad
        ly = pad

        if has_logo:
            # loop=1 keeps the static PNG alive for the full video duration
            # eof_action=pass lets the overlay continue when PNG stream ends
            filter_complex = (
                f"[0:v]{vf_scale}[base];"
                f"[1:v]scale={logo_size}:-1,loop=loop=-1:size=1:start=0[logo];"
                f"[base][logo]overlay={lx}:{ly}:eof_action=pass[overlaid];"
                f"[overlaid]{vf_subs}[v]"
            )
            map_args = ["-map", "[v]", "-map", "0:a"]
        else:
            filter_complex = (
                f"[0:v]{vf_scale},{vf_subs}[v]"
            )
            map_args = ["-map", "[v]", "-map", "0:a"]

        # 5. Outro
        outro_frame = build_outro_frame(cfg, target_w, target_h, tmp)
        main_video = tmp_path / "main.mp4"

        cmd_main = [
            "ffmpeg", "-y",
            *inputs,
            "-filter_complex", filter_complex,
            *map_args,
            "-c:v", out_cfg.get("codec", "libx264"),
            "-preset", out_cfg.get("preset", "medium"),
            "-crf", str(out_cfg.get("crf", 18)),
            "-c:a", "aac",
            "-b:a", out_cfg.get("audio_bitrate", "192k"),
            "-r", str(out_cfg.get("fps", 30)),
            "-pix_fmt", "yuv420p",
            str(main_video),
        ]

        print(f"  [ffmpeg] Compositing video...")
        _run(cmd_main)

        if outro_frame and outro_frame.exists():
            outro_duration = cfg.get("outro", {}).get("duration", 2.0)
            outro_video = tmp_path / "outro.mp4"
            _run([
                "ffmpeg", "-y",
                "-loop", "1", "-t", str(outro_duration), "-i", str(outro_frame),
                "-f", "lavfi", "-t", str(outro_duration), "-i", "anullsrc=cl=stereo:r=44100",
                "-c:v", "libx264", "-preset", "fast", "-crf", "22",
                "-c:a", "aac", "-b:a", "128k",
                "-r", "30", "-pix_fmt", "yuv420p",
                "-shortest",
                str(outro_video),
            ])

            concat_list = tmp_path / "concat.txt"
            concat_list.write_text(
                f"file '{main_video}'\nfile '{outro_video}'\n"
            )
            _run([
                "ffmpeg", "-y",
                "-f", "concat", "-safe", "0", "-i", str(concat_list),
                "-c", "copy",
                str(output_path),
            ])
        else:
            shutil.copy2(str(main_video), str(output_path))

        print(f"\n  [done] {output_path}")
        _notify_slack(cfg, output_path)


def _load_env():
    """Load .env file from the project directory into os.environ."""
    env_file = Path(__file__).parent / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def _notify_slack(cfg: dict, output_path: Path):
    """Post a completion message to Slack via Incoming Webhook."""
    _load_env()
    webhook_url = os.environ.get("SLACK_WEBHOOK_URL") or cfg.get("slack_webhook_url", "")
    if not webhook_url:
        return
    try:
        import urllib.request, json as _json
        size_mb = output_path.stat().st_size / 1_048_576
        payload = {
            "text": (
                f":clapper: *Video ready!* — The Fiber Dad\n"
                f"*File:* `{output_path.name}`\n"
                f"*Size:* {size_mb:.1f} MB\n"
                f"*Location:* Finished Video on TrueNAS (192.168.53.240)"
            )
        }
        data = _json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            webhook_url, data=data,
            headers={"Content-Type": "application/json"}
        )
        urllib.request.urlopen(req, timeout=10)
        print("  [slack] Notification sent.")
    except Exception as e:
        print(f"  [slack] Could not send notification: {e}")


def _run(cmd: list):
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"\n  [ffmpeg ERROR]\n{result.stderr[-2000:]}")
        raise RuntimeError("ffmpeg failed")


# ── Folder scanning ────────────────────────────────────────────────────────────

PROCESSED_LOG = Path(__file__).parent / ".processed_videos.txt"
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}


def load_processed() -> set[str]:
    if not PROCESSED_LOG.exists():
        return set()
    return set(PROCESSED_LOG.read_text().splitlines())


def mark_processed(name: str):
    with open(PROCESSED_LOG, "a") as f:
        f.write(name + "\n")


def scan_and_process(cfg: dict, force: bool = False):
    input_dir = Path(cfg["nas_input_folder"])
    output_dir = Path(cfg["nas_output_folder"])

    if not input_dir.exists():
        print(f"[WARN] Input folder does not exist: {input_dir}")
        print(f"       Create it or check NAS mount.")
        return

    output_dir.mkdir(parents=True, exist_ok=True)

    processed = load_processed()
    videos = sorted([
        f for f in input_dir.iterdir()
        if f.suffix.lower() in VIDEO_EXTENSIONS
    ])

    if not videos:
        print(f"  No videos found in {input_dir}")
        return

    print(f"\n  Found {len(videos)} video(s) in {input_dir}")

    for video in videos:
        out_name = video.stem + "_edited.mp4"
        out_path = output_dir / out_name

        if not force and video.name in processed:
            print(f"  [skip] {video.name} (already processed)")
            continue
        if out_path.exists() and not force:
            print(f"  [skip] {video.name} (output exists)")
            mark_processed(video.name)
            continue

        try:
            process_video(video, out_path, cfg)
            mark_processed(video.name)
        except Exception as e:
            print(f"\n  [ERROR] {video.name}: {e}")


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="The Fiber Dad - Short-Form Video Editor"
    )
    parser.add_argument("--watch", action="store_true",
                        help="Continuously watch input folder for new videos")
    parser.add_argument("--file", type=str,
                        help="Process a single video file")
    parser.add_argument("--output", type=str,
                        help="Output path for --file mode")
    parser.add_argument("--model", type=str,
                        help="Whisper model: tiny, base, small, medium, large")
    parser.add_argument("--force", action="store_true",
                        help="Re-process already processed videos")
    parser.add_argument("--config", type=str,
                        help="Path to config.json")
    args = parser.parse_args()

    check_deps()

    cfg_path = Path(args.config) if args.config else CONFIG_FILE
    cfg = json.loads(cfg_path.read_text())

    if args.model:
        cfg["whisper"]["model"] = args.model

    print("""
╔══════════════════════════════════════════════════════════╗
║       THE FIBER DAD — Short-Form Video Editor            ║
║   Auto-caption • Branding • TikTok/Reels/Shorts Ready    ║
╚══════════════════════════════════════════════════════════╝""")

    if args.file:
        input_path = Path(args.file)
        if not input_path.exists():
            print(f"[ERROR] File not found: {input_path}")
            sys.exit(1)
        if args.output:
            output_path = Path(args.output)
        else:
            output_path = Path(cfg["nas_output_folder"]) / (input_path.stem + "_edited.mp4")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        process_video(input_path, output_path, cfg)

    elif args.watch:
        interval = cfg.get("watch_mode", {}).get("interval_seconds", 30)
        print(f"\n  Watch mode — checking every {interval}s")
        print(f"  Input:  {cfg['nas_input_folder']}")
        print(f"  Output: {cfg['nas_output_folder']}")
        print("  Press Ctrl+C to stop\n")
        while True:
            try:
                scan_and_process(cfg, force=args.force)
                print(f"  [waiting {interval}s for new videos...]")
                time.sleep(interval)
            except KeyboardInterrupt:
                print("\n  Stopped.")
                break

    else:
        print(f"\n  Input:  {cfg['nas_input_folder']}")
        print(f"  Output: {cfg['nas_output_folder']}")
        scan_and_process(cfg, force=args.force)

    print("\nDone.")


if __name__ == "__main__":
    main()
