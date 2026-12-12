#!/usr/bin/env python3
"""카드 PNG(1080x1350)로 인스타 릴스용 세로 영상(1080x1920, 9:16)을 만든다(로컬 맥 전용).

  python3 scripts/make_reel.py --cards ../design/export/acquisition-1 \
      --out ../design/export/acquisition-1/reel.mp4
  python3 scripts/make_reel.py --cards DIR --out OUT --plan "1:2.5,2:5,4:6,7:4"   # 장·초 직접 지정

구성(기본): 표지 질문(01) → 답의 시작(02) → 바뀐 생각(04) → 마무리(07). 컷 전환, 무음.
- 카드는 가운데, 위아래 285px 여백은 카드 배경색(카드 왼쪽 위 픽셀, 약 #0E0E0E 검정)으로 채운다.
  --pad-color black 이면 순검정(#000000).
- 카드 문구 외에 글자를 덧붙이지 않는다.
- 사양(ADR-004): H.264 High, yuv420p, 30fps, 닫힌 GOP(1초), AAC 48kHz 스테레오 무음 트랙,
  moov 앞(+faststart), 편집 목록 없음. 만든 뒤 queue_lib.mp4_info 로 다시 확인한다.

ffmpeg 찾는 순서: 환경변수 FFMPEG_BIN → local/venv 의 imageio-ffmpeg 바이너리 →
imageio_ffmpeg 모듈 → PATH 의 ffmpeg. 맥에는 시스템 ffmpeg 가 없으므로 한 번만:
  python3 -m venv local/venv && local/venv/bin/pip install imageio-ffmpeg
"""
from __future__ import annotations

import argparse
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path
from typing import List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import queue_lib as ql  # noqa: E402

FPS = 30
CARD_SIZE = (1080, 1350)
REEL_W, REEL_H = ql.REEL_SIZE
DEFAULT_PLAN = "1:2.5,2:5,4:5,7:4"
TOTAL_MIN, TOTAL_MAX = 10.0, 20.0   # 채널 기준(경고만). 인스타 하한은 3초


class ReelError(Exception):
    pass


# ------------------------------------------------------------------ 구성

def parse_plan(text: str) -> List[Tuple[int, float]]:
    """'1:2.5,2:5' → [(1, 2.5), (2, 5.0)]. 장 번호는 01.png 의 1."""
    plan = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            n, sec = part.split(":")
            card, dur = int(n), float(sec)
        except ValueError:
            raise ReelError(f"--plan 형식 오류: {part!r} (예: 1:2.5)")
        if card < 1 or not (0.5 <= dur <= 15):
            raise ReelError(f"--plan 값 오류: {part!r} (장 1 이상, 0.5~15초)")
        plan.append((card, dur))
    if not plan:
        raise ReelError("--plan 이 비어 있습니다")
    total = sum(d for _, d in plan)
    if total < ql.REEL_MIN_SEC:
        raise ReelError(f"총 {total}초. 인스타 릴스는 {ql.REEL_MIN_SEC:.0f}초 이상이어야 합니다")
    return plan


def plan_warnings(plan: List[Tuple[int, float]]) -> List[str]:
    total = sum(d for _, d in plan)
    w = []
    if not (TOTAL_MIN <= total <= TOTAL_MAX):
        w.append(f"총 {total:g}초(채널 기준 {TOTAL_MIN:g}~{TOTAL_MAX:g}초)")
    if plan[0][0] != 1:
        w.append("첫 장이 표지(01)가 아닙니다")
    return w


def resolve_cards(cards_dir: Path, plan: List[Tuple[int, float]]) -> List[Path]:
    out = []
    for card, _ in plan:
        p = cards_dir / f"{card:02d}.png"
        if not p.exists():
            raise ReelError(f"카드가 없습니다: {p}")
        size = png_size(p)
        if size != CARD_SIZE:
            raise ReelError(f"{p.name}: 크기 {size[0]}x{size[1]}, 기대값 {CARD_SIZE[0]}x{CARD_SIZE[1]}")
        out.append(p)
    return out


# ------------------------------------------------------------------ PNG(표준 라이브러리)

def _png_chunks(path: Path):
    with open(path, "rb") as f:
        if f.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ReelError(f"{path.name}: PNG 파일이 아닙니다")
        while True:
            hdr = f.read(8)
            if len(hdr) < 8:
                return
            length, ctype = struct.unpack(">I4s", hdr)
            data = f.read(length)
            f.read(4)  # CRC
            yield ctype, data
            if ctype == b"IEND":
                return


def png_size(path: Path) -> Tuple[int, int]:
    for ctype, data in _png_chunks(path):
        if ctype == b"IHDR":
            w, h = struct.unpack(">II", data[:8])
            return w, h
    raise ReelError(f"{path.name}: PNG 크기를 읽지 못했습니다")


def png_corner_color(path: Path) -> str:
    """왼쪽 위 픽셀 색 '#RRGGBB'(8비트 RGB/RGBA 만). 첫 줄만 풀어 읽는다."""
    ihdr = None
    dec = zlib.decompressobj()
    raw = b""
    for ctype, data in _png_chunks(path):
        if ctype == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", data)
        elif ctype == b"IDAT":
            raw += dec.decompress(data, 64)
            if len(raw) >= 5:
                break
    if not ihdr:
        raise ReelError(f"{path.name}: IHDR 없음")
    _, _, depth, ctype_, _, _, interlace = ihdr
    if depth != 8 or ctype_ not in (2, 6) or interlace != 0:
        raise ReelError(f"{path.name}: 8비트 RGB/RGBA PNG 가 아니어서 배경색을 읽지 못했습니다")
    if len(raw) < 4:
        raise ReelError(f"{path.name}: 첫 픽셀을 읽지 못했습니다")
    # 첫 줄의 필터: 0 None, 1 Sub, 2 Up(첫 줄은 None 과 같음), 3 Average, 4 Paeth — 첫 픽셀은
    # 왼쪽·위가 모두 0 이라 3(Average) 은 값 그대로, 4(Paeth) 도 그대로다.
    r, g, b = raw[1], raw[2], raw[3]
    return f"#{r:02X}{g:02X}{b:02X}"


# ------------------------------------------------------------------ ffmpeg

def find_ffmpeg() -> str:
    env = os.environ.get("FFMPEG_BIN", "").strip()
    if env:
        return env
    venv = ql.ROOT / "local" / "venv" / "lib"
    for cand in sorted(venv.glob("python*/site-packages/imageio_ffmpeg/binaries/ffmpeg-*")):
        if os.access(cand, os.X_OK):
            return str(cand)
    try:
        import imageio_ffmpeg  # type: ignore
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise ReelError("ffmpeg 를 찾지 못했습니다. 한 번만: python3 -m venv local/venv && "
                    "local/venv/bin/pip install imageio-ffmpeg")


def build_command(ffmpeg: str, cards: List[Path], durations: List[float], pad_color: str,
                  out: Path) -> List[str]:
    """카드마다 정지 화면 구간을 만들고 이어 붙인다. 컷 전환, 무음 AAC 트랙."""
    total = round(sum(durations), 3)
    top = (REEL_H - CARD_SIZE[1]) // 2
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    for card, dur in zip(cards, durations):
        cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:g}", "-i", str(card)]
    cmd += ["-f", "lavfi", "-t", f"{total:g}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    chains = []
    for i in range(len(cards)):
        chains.append(f"[{i}:v]scale={CARD_SIZE[0]}:{CARD_SIZE[1]},"
                      f"pad={REEL_W}:{REEL_H}:0:{top}:color={pad_color},"
                      f"setsar=1,fps={FPS},format=yuv420p[v{i}]")
    chains.append("".join(f"[v{i}]" for i in range(len(cards))) + f"concat=n={len(cards)}:v=1:a=0[v]")
    cmd += ["-filter_complex", ";".join(chains),
            "-map", "[v]", "-map", f"{len(cards)}:a",
            "-c:v", "libx264", "-profile:v", "high", "-level:v", "4.1", "-pix_fmt", "yuv420p",
            "-preset", "slow", "-tune", "stillimage", "-crf", "18",
            "-maxrate", "8M", "-bufsize", "16M",
            "-r", str(FPS), "-g", str(FPS), "-keyint_min", str(FPS), "-sc_threshold", "0",
            "-flags", "+cgop",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-t", f"{total:g}",
            "-movflags", "+faststart", "-use_editlist", "0",
            "-metadata", "title=", "-map_metadata", "-1",
            str(out)]
    return cmd


def verify(out: Path, expected_total: float) -> dict:
    info = ql.mp4_info(out)
    item = ql.QueueItem(slug="reel-check", path=out.parent,
                        data={"caption": "x", "reel": {"file": out.name}})
    warnings = ql.validate_reel(item, require_file=True)
    if warnings:
        raise ReelError("만든 영상이 사양 확인을 통과하지 못했습니다: " + "; ".join(warnings))
    if abs(info["duration"] - expected_total) > 0.25:
        raise ReelError(f"영상 길이 {info['duration']:.2f}초, 기대 {expected_total:g}초")
    return info


def make_reel(cards_dir: Path, out: Path, plan_text: str = DEFAULT_PLAN, pad: str = "auto",
              ffmpeg: Optional[str] = None, log=print) -> dict:
    plan = parse_plan(plan_text)
    for w in plan_warnings(plan):
        log(f"경고: {w}")
    cards = resolve_cards(cards_dir, plan)
    if pad == "auto":
        pad_color = png_corner_color(cards[0])
    elif pad == "black":
        pad_color = "#000000"
    else:
        pad_color = pad
    durations = [d for _, d in plan]
    if out.suffix.lower() != ".mp4":
        raise ReelError("--out 은 .mp4 여야 합니다")
    out.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = ffmpeg or find_ffmpeg()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_out = Path(tmp) / out.name
        res = subprocess.run(build_command(ffmpeg, cards, durations, pad_color, tmp_out),
                             capture_output=True, text=True)
        if res.returncode != 0 or not tmp_out.exists():
            raise ReelError(f"ffmpeg 실패: {res.stderr.strip()[-800:]}")
        info = verify(tmp_out, sum(durations))
        shutil.move(str(tmp_out), out)
    parts = " → ".join(f"{c:02d}({d:g}s)" for c, d in plan)
    log(f"릴스 저장: {out} — {info['duration']:.2f}초, {out.stat().st_size // 1024}KB, "
        f"여백 {pad_color}, 구성 {parts}")
    return {"duration": info["duration"], "plan": plan, "pad_color": pad_color,
            "bytes": out.stat().st_size}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="카드 PNG → 인스타 릴스 mp4(1080x1920, 무음)")
    ap.add_argument("--cards", required=True, help="01.png… 가 있는 폴더")
    ap.add_argument("--out", required=True, help="저장할 .mp4 경로")
    ap.add_argument("--plan", default=DEFAULT_PLAN, help=f"장:초 목록(기본 {DEFAULT_PLAN})")
    ap.add_argument("--pad-color", default="auto", help="auto(카드 배경색) | black | #RRGGBB")
    args = ap.parse_args(argv)
    try:
        make_reel(Path(args.cards), Path(args.out), args.plan, args.pad_color)
    except (ReelError, ql.QueueError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
