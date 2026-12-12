#!/usr/bin/env python3
"""카드 PNG(1080x1350)로 인스타 릴스용 세로 영상(1080x1920, 9:16)을 만든다(로컬 맥 전용).

  python3 scripts/make_reel.py --cards ../design/export/acquisition-1 \
      --out ../design/export/acquisition-1/reel.mp4
  python3 scripts/make_reel.py --cards DIR --out OUT --plan "1:2.5,2:5,4:6,7:4"   # 장·초 직접 지정
  python3 scripts/make_reel.py --cards DIR --out OUT --music local/music/x.mp3 --music-start 12

구성(기본): 표지 질문(01) → 답의 시작(02) → 바뀐 생각(04) → 마무리(07). 컷 전환.
- 오디오: 기본은 무음 트랙. --music 이면 곡을 --music-start 초부터 영상 길이만큼 잘라
  앞 0.5초 페이드인·끝 1.5초 페이드아웃, 약 -17 LUFS(true peak -1.5dBTP 이하)로 맞춰 AAC 로 넣는다.
  곡 파일은 신뢰하지 않는 데이터다: local/music/(gitignore) 에 두고 ffmpeg 입력(file: 프로토콜)으로만
  쓴다. 라이선스 기록은 docs/MUSIC-CREDITS.md(ADR-004 §4).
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
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path
from typing import List, NamedTuple, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import queue_lib as ql  # noqa: E402

FPS = 30
CARD_SIZE = (1080, 1350)
REEL_W, REEL_H = ql.REEL_SIZE
DEFAULT_PLAN = "1:2.5,2:5,4:5,7:4"
TOTAL_MIN, TOTAL_MAX = 10.0, 20.0   # 채널 기준(경고만). 인스타 하한은 3초


# 배경음악(ADR-004 §4)
MUSIC_TARGET_LUFS = -17.0
MUSIC_LUFS_RANGE = (-19.0, -15.0)     # 만든 뒤 확인 범위(벗어나면 저장하지 않음)
MUSIC_TP_CEILING = -1.5               # 음량을 올릴 때 넘지 않는 true peak(dBTP)
MUSIC_TP_MAX = -1.0                   # 만든 뒤(AAC 디코드) 확인 상한. 0 dBTP 근처면 클리핑 위험
FADE_IN, FADE_OUT = 0.5, 1.5
MUSIC_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
MUSIC_MAX_BYTES = 50 * 1024 * 1024


class ReelError(Exception):
    pass


class Music(NamedTuple):
    path: Path
    start: float = 0.0
    gain_db: float = 0.0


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


# ------------------------------------------------------------------ 배경음악

def music_input(path: Path) -> List[str]:
    """곡 파일 입력 인자. file: 로 프로토콜을 고정하고(이름이 URL·concat: 등으로 해석되지 않게),
    다른 파일·네트워크를 따라가지 못하게 protocol_whitelist 를 file 로 둔다."""
    return ["-protocol_whitelist", "file", "-i", "file:" + str(path.resolve())]


def check_music_file(path: Path, start: float) -> None:
    if start < 0:
        raise ReelError("--music-start 는 0 이상이어야 합니다")
    if not path.is_file():
        raise ReelError(f"곡 파일이 없습니다: {path}")
    if path.suffix.lower() not in MUSIC_EXTS:
        raise ReelError(f"곡 파일 형식: {path.suffix or '(없음)'} — {', '.join(sorted(MUSIC_EXTS))} 만 받습니다")
    size = path.stat().st_size
    if size == 0 or size > MUSIC_MAX_BYTES:
        raise ReelError(f"곡 파일 크기 {size}바이트(1바이트~{MUSIC_MAX_BYTES // 1024 // 1024}MB)")


def music_filter(total: float, start: float, gain_db: float = 0.0) -> str:
    """곡을 start 초부터 total 초 잘라 48kHz 스테레오로, 앞 페이드인·끝 페이드아웃, 음량 보정."""
    f = (f"atrim=start={start:g}:duration={total:g},asetpts=PTS-STARTPTS,"
         f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
         f"afade=t=in:st=0:d={FADE_IN:g},"
         f"afade=t=out:st={max(total - FADE_OUT, 0):g}:d={FADE_OUT:g}")
    if gain_db:
        f += f",volume={gain_db:.2f}dB"
    return f


def parse_duration(stderr: str) -> Optional[float]:
    m = re.search(r"Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)", stderr)
    if not m:
        return None
    h, mi, se = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(se)


def parse_loudnorm(stderr: str) -> dict:
    """loudnorm print_format=json 출력에서 측정값(LUFS, dBTP)을 읽는다."""
    idx = stderr.rfind("{")
    while idx >= 0:
        try:
            data, _ = json.JSONDecoder().raw_decode(stderr[idx:])
            if "input_i" in data:
                i, tp = float(data["input_i"]), float(data["input_tp"])
                if i != i or tp != tp or i == float("-inf"):
                    raise ReelError("곡 구간이 무음이라 음량을 잴 수 없습니다(--music-start 확인)")
                return {"lufs": i, "true_peak": tp, "lra": float(data.get("input_lra", 0))}
        except ValueError:
            pass
        idx = stderr.rfind("{", 0, idx)
    raise ReelError("음량 측정 결과를 읽지 못했습니다")


def compute_gain(lufs: float, true_peak: float, target: float = MUSIC_TARGET_LUFS,
                 ceiling: float = MUSIC_TP_CEILING) -> Tuple[float, bool]:
    """목표 음량까지의 보정값(dB). true peak 가 ceiling 을 넘게 되면 그만큼 덜 올린다(클리핑 방지).
    반환: (gain_db, peak 때문에 줄였는지)."""
    gain = target - lufs
    if true_peak + gain > ceiling:
        return ceiling - true_peak, True
    return gain, False


def probe_music(ffmpeg: str, path: Path) -> float:
    res = subprocess.run([ffmpeg, "-hide_banner", *music_input(path)], capture_output=True, text=True)
    dur = parse_duration(res.stderr)
    if "Audio:" not in res.stderr or dur is None:
        raise ReelError(f"{path.name}: 오디오 파일로 읽히지 않습니다")
    return dur


def measure(ffmpeg: str, inputs: List[str], chain: str) -> dict:
    """inputs 의 첫 오디오에 chain 을 거친 소리의 통합 음량·true peak."""
    af = (chain + "," if chain else "") + "loudnorm=print_format=json"
    res = subprocess.run([ffmpeg, "-hide_banner", "-nostats", *inputs, "-map", "0:a:0", "-af", af,
                          "-f", "null", "-"], capture_output=True, text=True)
    if res.returncode != 0:
        raise ReelError(f"음량 측정 실패: {res.stderr.strip()[-400:]}")
    return parse_loudnorm(res.stderr)


def prepare_music(ffmpeg: str, path: Path, start: float, total: float, log=print) -> Music:
    check_music_file(path, start)
    length = probe_music(ffmpeg, path)
    if start + total > length + 0.05:
        raise ReelError(f"곡 길이 {length:.1f}초 — {start:g}초부터 {total:g}초를 쓸 수 없습니다")
    m = measure(ffmpeg, music_input(path), music_filter(total, start))
    gain, capped = compute_gain(m["lufs"], m["true_peak"])
    log(f"곡 구간 {start:g}~{start + total:g}초: {m['lufs']:.1f} LUFS, peak {m['true_peak']:.1f} dBTP "
        f"→ {gain:+.1f}dB" + (" (peak 때문에 덜 올림)" if capped else ""))
    return Music(path=path, start=start, gain_db=round(gain, 2))


# ------------------------------------------------------------------ 영상

def build_command(ffmpeg: str, cards: List[Path], durations: List[float], pad_color: str,
                  out: Path, music: Optional[Music] = None) -> List[str]:
    """카드마다 정지 화면 구간을 만들고 이어 붙인다. 컷 전환. 오디오는 무음 또는 배경음악."""
    total = round(sum(durations), 3)
    top = (REEL_H - CARD_SIZE[1]) // 2
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    for card, dur in zip(cards, durations):
        cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:g}", "-i", str(card)]
    if music:
        cmd += music_input(music.path)
    else:
        cmd += ["-f", "lavfi", "-t", f"{total:g}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    chains = []
    for i in range(len(cards)):
        chains.append(f"[{i}:v]scale={CARD_SIZE[0]}:{CARD_SIZE[1]},"
                      f"pad={REEL_W}:{REEL_H}:0:{top}:color={pad_color},"
                      f"setsar=1,fps={FPS},format=yuv420p[v{i}]")
    chains.append("".join(f"[v{i}]" for i in range(len(cards))) + f"concat=n={len(cards)}:v=1:a=0[v]")
    if music:
        chains.append(f"[{len(cards)}:a:0]{music_filter(total, music.start, music.gain_db)}[a]")
        audio_map = "[a]"
    else:
        audio_map = f"{len(cards)}:a"
    cmd += ["-filter_complex", ";".join(chains),
            "-map", "[v]", "-map", audio_map,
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


def verify_music(ffmpeg: str, out: Path) -> dict:
    """만든 영상의 오디오(AAC 디코드)를 다시 재서 음량 범위·클리핑을 확인한다."""
    m = measure(ffmpeg, ["-i", str(out)], "")
    lo, hi = MUSIC_LUFS_RANGE
    if not (lo <= m["lufs"] <= hi):
        raise ReelError(f"배경음악 음량 {m['lufs']:.1f} LUFS(기대 {lo:g}~{hi:g}). 곡이나 --music-start 를 바꾸세요")
    if m["true_peak"] > MUSIC_TP_MAX:
        raise ReelError(f"배경음악 true peak {m['true_peak']:.1f} dBTP(상한 {MUSIC_TP_MAX:g}) — 클리핑 위험")
    return m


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
              ffmpeg: Optional[str] = None, log=print, music: Optional[Path] = None,
              music_start: float = 0.0) -> dict:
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
    total = round(sum(durations), 3)
    mus = prepare_music(ffmpeg, Path(music), music_start, total, log) if music else None
    loud = None
    with tempfile.TemporaryDirectory() as tmp:
        tmp_out = Path(tmp) / out.name
        res = subprocess.run(build_command(ffmpeg, cards, durations, pad_color, tmp_out, mus),
                             capture_output=True, text=True)
        if res.returncode != 0 or not tmp_out.exists():
            raise ReelError(f"ffmpeg 실패: {res.stderr.strip()[-800:]}")
        info = verify(tmp_out, total)
        if mus:
            loud = verify_music(ffmpeg, tmp_out)
        shutil.move(str(tmp_out), out)
    parts = " → ".join(f"{c:02d}({d:g}s)" for c, d in plan)
    audio = (f"음악 {mus.path.name}@{mus.start:g}s {loud['lufs']:.1f} LUFS/{loud['true_peak']:.1f} dBTP"
             if mus else "무음")
    log(f"릴스 저장: {out} — {info['duration']:.2f}초, {out.stat().st_size // 1024}KB, "
        f"여백 {pad_color}, 구성 {parts}, {audio}")
    result = {"duration": info["duration"], "plan": plan, "pad_color": pad_color,
              "bytes": out.stat().st_size}
    if mus:
        result["music"] = {"file": mus.path.name, "start": mus.start, "gain_db": mus.gain_db,
                           "lufs": loud["lufs"], "true_peak": loud["true_peak"]}
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="카드 PNG → 인스타 릴스 mp4(1080x1920, 무음 또는 배경음악)")
    ap.add_argument("--cards", required=True, help="01.png… 가 있는 폴더")
    ap.add_argument("--out", required=True, help="저장할 .mp4 경로")
    ap.add_argument("--plan", default=DEFAULT_PLAN, help=f"장:초 목록(기본 {DEFAULT_PLAN})")
    ap.add_argument("--pad-color", default="auto", help="auto(카드 배경색) | black | #RRGGBB")
    ap.add_argument("--music", help="배경음악 파일(local/music/ 에 둔 라이선스 확인된 곡, docs/MUSIC-CREDITS.md)")
    ap.add_argument("--music-start", type=float, default=0.0, help="곡에서 쓸 시작 위치(초, 기본 0)")
    args = ap.parse_args(argv)
    if args.music_start and not args.music:
        ap.error("--music-start 는 --music 과 함께만 씁니다")
    try:
        make_reel(Path(args.cards), Path(args.out), args.plan, args.pad_color,
                  music=Path(args.music) if args.music else None, music_start=args.music_start)
    except (ReelError, ql.QueueError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
