#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["mlx-whisper==0.4.3"]
#
# [tool.uv]
# # mlx-whisper lists torch but only needs it to convert models, which this script never does
# override-dependencies = ["torch ; sys_platform == 'never'"]
# ///
"""Transcribe a folder of recordings locally on Apple Silicon.

Usage: uv run --locked transcribe.py FOLDER [--only TEXT] [--language uk] [--force]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

MEDIA = {".mov", ".mp4", ".m4v", ".mkv", ".webm", ".m4a", ".mp3", ".wav"}
DEFAULT_MODEL = "mlx-community/whisper-large-v3-mlx"
TARGET_DB = -27.0  # level before dynaudnorm evens out loud and quiet speakers
SILENT_GAP_DB = 25.0  # a channel this much quieter than the loudest is treated as empty
HALLUCINATIONS = ("thanks for watching", "thank you for watching", "дякую за перегляд",
                  "спасибо за просмотр", "субтитри", "субтитры", "subtitles by")


def hms(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, check=True, capture_output=True, text=True)
    except FileNotFoundError:
        sys.exit(f"{cmd[0]} not found. Install it with: brew install ffmpeg")
    except subprocess.CalledProcessError as e:
        raise RuntimeError(e.stderr.strip()[-400:] or f"{cmd[0]} failed") from e


def probe(path: Path) -> tuple[float, int]:
    out = run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
               "stream=channels:format=duration", "-of", "json", str(path)]).stdout
    info = json.loads(out)
    if not info.get("streams"):
        raise RuntimeError("no audio track")
    return float(info["format"]["duration"]), int(info["streams"][0]["channels"])


def channel_levels(path: Path, channels: int) -> list[float]:
    """RMS level in dB of every channel."""
    err = run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(path), "-map", "0:a:0", "-vn",
               "-af", "astats=measure_perchannel=RMS_level:measure_overall=none",
               "-f", "null", "-"]).stderr
    levels = [float(v) if "inf" not in v and "nan" not in v else -200.0
              for v in re.findall(r"RMS level dB:\s*(\S+)", err)]
    if len(levels) != channels:
        raise RuntimeError("could not measure audio level")
    return levels


def build_filter(levels: list[float]) -> str:
    """Drop empty channels, bring speech to a usable level, even out speakers."""
    loudest = max(levels)
    if loudest < -85:
        raise RuntimeError("audio track is silent")
    used = [i for i, db in enumerate(levels) if loudest - db < SILENT_GAP_DB]
    mix = "+".join(f"{1 / len(used):.4f}*c{i}" for i in used)
    gain = max(-20.0, min(50.0, TARGET_DB - loudest))
    return f"pan=mono|c0={mix},highpass=f=80,volume={gain:.1f}dB,dynaudnorm=f=250:g=15:m=20"


def extract(src: Path, wav: Path, audio_filter: str) -> None:
    run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-i", str(src), "-map", "0:a:0", "-vn",
         "-af", audio_filter, "-ar", "16000", "-c:a", "pcm_s16le", str(wav)])


def detect_language(audio, model_name: str) -> str:
    """Majority vote over 5 windows: one window is easily fooled by similar languages."""
    import mlx.core as mx
    from mlx_whisper.audio import N_FRAMES, N_SAMPLES, log_mel_spectrogram, pad_or_trim
    from mlx_whisper.transcribe import ModelHolder

    model = ModelHolder.get_model(model_name, mx.float16)
    votes = []
    for i in range(1, 6):
        start = max(0, min(len(audio) * i // 6, len(audio) - N_SAMPLES))
        mel = log_mel_spectrogram(audio[start:start + N_SAMPLES], n_mels=model.dims.n_mels)
        mel = pad_or_trim(mel, N_FRAMES, axis=-2).astype(mx.float16)
        _, probs = model.detect_language(mel)
        votes.append(max(probs, key=probs.get))
    print(f"  language votes: {votes}", flush=True)
    return Counter(votes).most_common(1)[0][0]


def paragraphs(segments: list[dict], length: float = 45.0) -> list[tuple[float, str]]:
    out, buf, start = [], [], 0.0
    for seg in segments:
        text = seg["text"].strip()
        if not text:
            continue
        if not buf:
            start = seg["start"]
        buf.append(text)
        if seg["end"] - start >= length:
            out.append((start, " ".join(buf)))
            buf = []
    if buf:
        out.append((start, " ".join(buf)))
    return out


def find_problems(segments: list[dict], duration: float) -> list[str]:
    """Places a human or an agent should look at. Heuristics, not proof."""
    segs = [s for s in segments if s["text"].strip()]
    if not segs:
        return ["no speech found"]
    problems, repeat, end = [], 1, 0.0
    for i, s in enumerate(segs):
        text = s["text"].strip().lower()
        if s["start"] - end > 60:
            problems.append(f"{hms(end)}-{hms(s['start'])}: no text for over 60 s")
        same = i > 0 and text == segs[i - 1]["text"].strip().lower()
        repeat = repeat + 1 if same else 1
        if repeat == 3:
            problems.append(f"{hms(s['start'])}: same sentence repeated 3+ times")
        if any(h in text for h in HALLUCINATIONS):
            problems.append(f"{hms(s['start'])}: possibly invented text: {s['text'].strip()[:60]}")
        end = max(end, s["end"])
    if duration - end > 60:
        problems.append(f"{hms(end)}-{hms(duration)}: no text until the end")
    return problems


def write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def process(src: Path, out: Path, args: argparse.Namespace) -> None:
    started = time.time()
    duration, channels = probe(src)
    levels = channel_levels(src, channels)
    audio_filter = build_filter(levels)
    print(f"  {hms(duration)}, channel levels {[round(x) for x in levels]} dB", flush=True)

    import mlx_whisper
    from mlx_whisper.audio import load_audio

    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "audio.wav"
        extract(src, wav, audio_filter)
        language = args.language or detect_language(load_audio(str(wav)), args.model)
        result = mlx_whisper.transcribe(
            str(wav), path_or_hf_repo=args.model, language=language, task="transcribe",
            condition_on_previous_text=False, verbose=False)

    segments = result["segments"]
    problems = find_problems(segments, duration)
    body = [f"# {src.stem}", "", f"- Source: `{src.name}`", f"- Duration: {hms(duration)}",
            f"- Language: {language}", f"- Model: `{args.model}`", ""]
    for start, text in paragraphs(segments):
        body += [f"[{hms(start)}] {text}", ""]
    (out / "raw").mkdir(parents=True, exist_ok=True)
    write(out / "raw" / f"{src.name}.json", json.dumps(
        {"source": src.name, "duration": duration, "language": language, "model": args.model,
         "audio_filter": audio_filter, "problems": problems, "segments": segments},
        ensure_ascii=False, indent=1))
    write(out / f"{src.name}.md", "\n".join(body))
    for p in problems:
        print(f"  CHECK {p}", flush=True)
    print(f"  done in {time.time() - started:.0f} s", flush=True)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("folder", type=Path, help="folder with recordings")
    p.add_argument("--only", help="process only files whose name contains this text")
    p.add_argument("--language", help="force a language code, e.g. en, uk, de")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--force", action="store_true", help="redo finished files, replacing manual edits")
    args = p.parse_args()

    if not args.folder.is_dir():
        p.error(f"not a folder: {args.folder}")
    files = sorted(f for f in args.folder.iterdir()
                   if f.is_file() and f.suffix.lower() in MEDIA and not f.name.startswith("."))
    if args.only:
        files = [f for f in files if args.only.lower() in f.name.lower()]
    if not files:
        print("No matching recordings found.")
        return 1

    out, failed = args.folder / "transcripts", 0
    for f in files:
        if (out / f"{f.name}.md").exists() and not args.force:
            print(f"SKIP {f.name}", flush=True)
            continue
        print(f"=== {f.name}", flush=True)
        try:
            process(f, out, args)
        except Exception as e:
            failed += 1
            print(f"  FAIL {e}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
