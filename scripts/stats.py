"""@ilgo.gochim 게시물 조회수·반응 집계(읽기 전용). ADR-005.

- 계정의 모든 게시물(카드뉴스 캐러셀·릴스)과 queue/*/posted.json 의 media_id 를 합쳐
  게시물별 인사이트(views, reach, saved, likes, comments, shares, total_interactions …)와
  계정 팔로워 수를 읽어 stats/ 아래 CSV 에 날짜(KST)별로 쌓고, stats/summary.md 를 다시 만든다.
- **GET 만 쓴다.** 게시·좋아요·팔로우 같은 쓰기 호출은 이 파일에 없다(테스트가 확인).
- 지표 하나가 미지원이어도 전체가 멈추지 않는다: 한꺼번에 요청 → 실패하면 지표별로 다시 요청.
- 인사이트 권한(instagram_manage_insights)이 없으면 좋아요·댓글 수와 팔로워 수만 기록하고 종료 코드 3.

사용:
  python3 scripts/stats.py collect      # GitHub Actions(조회수 집계 워크플로)에서. 토큰은 Secret
  python3 scripts/stats.py summary      # CSV 로 summary.md 만 다시 만들기(API 호출 없음)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ig_api import INSIGHTS_SCOPE, ApiError, InstagramClient  # noqa: E402
import queue_lib as ql  # noqa: E402

STATS_DIR = ql.ROOT / "stats"
MEDIA_CSV = "media_daily.csv"
ACCOUNT_CSV = "account_daily.csv"
SUMMARY_MD = "summary.md"

KIND_CARD = "카드뉴스"
KIND_REEL = "릴스"
KIND_OTHER = "기타"

# 2026-12 공식 문서(Instagram Media Insights, v27.0) 기준. impressions·plays 는 폐지돼 넣지 않는다.
COMMON_METRICS = ("views", "reach", "saved", "likes", "comments", "shares", "total_interactions")
FEED_METRICS = COMMON_METRICS + ("follows", "profile_visits")
REEL_METRICS = COMMON_METRICS + ("ig_reels_avg_watch_time", "ig_reels_video_view_total_time",
                                 "reels_skip_rate")

METRIC_COLUMNS = ("views", "reach", "saved", "likes", "comments", "shares", "total_interactions",
                  "follows", "profile_visits", "ig_reels_avg_watch_time",
                  "ig_reels_video_view_total_time", "reels_skip_rate")
MEDIA_COLUMNS = (("date", "collected_at", "media_id", "slug", "kind", "media_product_type",
                  "media_type", "posted_at", "permalink")
                 + METRIC_COLUMNS + ("like_count", "comments_count", "note"))
ACCOUNT_COLUMNS = ("date", "collected_at", "username", "followers_count", "follows_count",
                   "media_count", "insights_scope")

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_CONFIG = 2
EXIT_NO_INSIGHTS = 3


# ---------------------------------------------------------------- 순수 함수

def kind_of(media: dict) -> str:
    if media.get("media_product_type") == "REELS":
        return KIND_REEL
    if media.get("media_type") == "CAROUSEL_ALBUM":
        return KIND_CARD
    return KIND_OTHER


def metrics_for(media: dict) -> Tuple[str, ...]:
    return REEL_METRICS if kind_of(media) == KIND_REEL else FEED_METRICS


def posted_index(queue_dir: Path) -> Dict[str, Tuple[str, str]]:
    """posted.json 에서 media_id → (slug, 구분). 캐러셀과 reel.media_id 를 모두 담는다."""
    out: Dict[str, Tuple[str, str]] = {}
    for p in sorted(Path(queue_dir).glob(f"*/{ql.POSTED_FILE}")):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        slug = rec.get("slug") or p.parent.name
        if rec.get("media_id"):
            out[str(rec["media_id"])] = (slug, KIND_CARD)
        reel = rec.get("reel") or {}
        if reel.get("media_id"):
            out[str(reel["media_id"])] = (slug, KIND_REEL)
    return out


def fetch_insights(client: InstagramClient, media_id: str, metrics: Iterable[str],
                   log: Callable[[str], None]) -> Tuple[Dict[str, float], List[str]]:
    """한꺼번에 요청하고, 실패하면 지표별로 다시. (값, 못 읽은 지표 메모) 를 돌려준다."""
    metrics = list(metrics)
    try:
        return client.media_insights(media_id, metrics), []
    except ApiError as e:
        if e.transient:
            raise
        first = e
    values: Dict[str, float] = {}
    missing: List[str] = []
    for m in metrics:
        try:
            values.update(client.media_insights(media_id, [m]))
        except ApiError as e:
            if e.transient:
                raise
            missing.append(m)
    if missing:
        log(f"  {media_id}: 못 읽은 지표 {', '.join(missing)} (첫 오류: {first})")
    return values, missing


def merge_rows(existing: List[dict], new: List[dict], key: Tuple[str, ...]) -> List[dict]:
    """같은 키(예: 날짜+media_id)는 새 값으로 바꾼다. 하루에 여러 번 돌려도 하루 한 줄."""
    new_keys = {tuple(r.get(k, "") for k in key) for r in new}
    kept = [r for r in existing if tuple(r.get(k, "") for k in key) not in new_keys]
    rows = kept + new
    rows.sort(key=lambda r: tuple(r.get(k, "") for k in key))
    return rows


def read_csv(path: Path) -> List[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, columns: Iterable[str], rows: List[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(columns), extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in columns})
    tmp.replace(path)


def _num(v) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _fmt(v: Optional[float], digits: int = 0) -> str:
    if v is None:
        return "-"
    if digits == 0:
        return f"{v:,.0f}"
    return f"{v:,.{digits}f}"


def _ig_time(ts: str) -> Optional[datetime]:
    for fmt in ("%Y-%m-%dT%H:%M:%S%z",):
        try:
            return datetime.strptime(ts, fmt)
        except (TypeError, ValueError):
            pass
    return None


def latest_rows(rows: List[dict]) -> List[dict]:
    """게시물마다 가장 최근 날짜의 한 줄."""
    best: Dict[str, dict] = {}
    for r in rows:
        mid = r.get("media_id", "")
        if mid not in best or r.get("date", "") >= best[mid].get("date", ""):
            best[mid] = r
    return sorted(best.values(), key=lambda r: r.get("posted_at", ""))


def _value(r: dict, metric: str) -> Optional[float]:
    """인사이트 값. likes·comments 는 인사이트가 없으면 기본 필드(like_count 등)로 대신한다."""
    v = _num(r.get(metric))
    if v is None and metric == "likes":
        v = _num(r.get("like_count"))
    if v is None and metric == "comments":
        v = _num(r.get("comments_count"))
    return v


def averages(rows: List[dict], kind: str, metrics: Iterable[str]) -> Tuple[int, Dict[str, Optional[float]]]:
    sel = [r for r in rows if r.get("kind") == kind]
    out: Dict[str, Optional[float]] = {}
    for m in metrics:
        vals = [v for v in (_value(r, m) for r in sel) if v is not None]
        out[m] = sum(vals) / len(vals) if vals else None
    return len(sel), out


SUMMARY_METRICS = (("views", "조회"), ("reach", "도달"), ("likes", "좋아요"), ("comments", "댓글"),
                   ("saved", "저장"), ("shares", "공유"), ("total_interactions", "반응 합계"))


def render_summary(media_rows: List[dict], account_rows: List[dict], now: datetime) -> str:
    latest = latest_rows(media_rows)
    acc = sorted(account_rows, key=lambda r: r.get("date", ""))
    lines: List[str] = []
    lines.append("# @ilgo.gochim 조회수·반응 요약")
    lines.append("")
    lines.append(f"자동 생성(scripts/stats.py, ADR-005). 마지막 집계: {now.astimezone(ql.KST):%Y-%m-%d %H:%M} KST. "
                 f"날짜별 원자료는 `{MEDIA_CSV}`, `{ACCOUNT_CSV}`.")
    lines.append("")
    if acc:
        last = acc[-1]
        f_now = _num(last.get("followers_count"))
        prev = acc[-2] if len(acc) >= 2 else None
        delta = ""
        if prev and f_now is not None and _num(prev.get("followers_count")) is not None:
            d = f_now - _num(prev.get("followers_count"))
            delta = f" (전 집계 {prev['date']} 대비 {d:+.0f})"
        lines.append(f"- 팔로워: **{_fmt(f_now)}**{delta}, 게시물 {last.get('media_count', '-')}개")
        if last.get("insights_scope") != "yes":
            lines.append("- **인사이트 권한(instagram_manage_insights)이 토큰에 없어 조회·도달·저장·공유는 비어 있습니다.** "
                         "좋아요·댓글 수만 기록됩니다. 토큰 재발급: SETUP.md 9단계.")
    lines.append("- 인스타 인사이트는 최대 48시간 늦게 반영됩니다. 최근 이틀 게시물 수치는 더 오를 수 있습니다.")
    lines.append("")

    # 릴스 vs 카드뉴스
    keys = [m for m, _ in SUMMARY_METRICS]
    lines.append("## 릴스 vs 카드뉴스 (게시물당 평균, 최신 값)")
    lines.append("")
    lines.append("| 종류 | 게시물 수 | " + " | ".join(lbl for _, lbl in SUMMARY_METRICS) + " | 평균 시청(초) |")
    lines.append("|---|---:|" + "---:|" * len(SUMMARY_METRICS) + "---:|")
    for kind in (KIND_CARD, KIND_REEL):
        n, avg = averages(latest, kind, keys + ["ig_reels_avg_watch_time"])
        watch = avg.get("ig_reels_avg_watch_time")
        lines.append(f"| {kind} | {n} | " + " | ".join(_fmt(avg[m], 1) for m in keys)
                     + f" | {_fmt(watch / 1000 if watch is not None else None, 1)} |")
    lines.append("")
    lines.append("게시 시기가 달라 단순 평균은 오래된 카드뉴스에 유리합니다. 같은 편끼리(같은 날 게시) 비교는 아래 표.")
    lines.append("")

    # 같은 편 짝 비교
    by_slug: Dict[str, Dict[str, dict]] = {}
    for r in latest:
        if r.get("slug"):
            by_slug.setdefault(r["slug"], {})[r.get("kind", "")] = r
    pairs = [(s, d) for s, d in sorted(by_slug.items()) if KIND_CARD in d and KIND_REEL in d]
    if pairs:
        lines.append("### 같은 편 카드뉴스 vs 릴스")
        lines.append("")
        lines.append("| 편 | 카드 조회 | 릴스 조회 | 카드 도달 | 릴스 도달 | 카드 반응 합계 | 릴스 반응 합계 | 릴스 평균 시청(초) |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for slug, d in pairs:
            c, rl = d[KIND_CARD], d[KIND_REEL]
            watch = _num(rl.get("ig_reels_avg_watch_time"))
            lines.append(f"| {slug} | {_fmt(_value(c, 'views'))} | {_fmt(_value(rl, 'views'))} | "
                         f"{_fmt(_value(c, 'reach'))} | {_fmt(_value(rl, 'reach'))} | "
                         f"{_fmt(_value(c, 'total_interactions'))} | {_fmt(_value(rl, 'total_interactions'))} | "
                         f"{_fmt(watch / 1000 if watch is not None else None, 1)} |")
        lines.append("")

    # 게시물별
    lines.append("## 게시물별 최신 지표")
    lines.append("")
    lines.append("| 게시일(KST) | 종류 | 편 | " + " | ".join(lbl for _, lbl in SUMMARY_METRICS) + " | 집계일 | 링크 |")
    lines.append("|---|---|---|" + "---:|" * len(SUMMARY_METRICS) + "---|---|")
    for r in reversed(latest):
        t = _ig_time(r.get("posted_at", ""))
        day = t.astimezone(ql.KST).strftime("%Y-%m-%d") if t else "-"
        link = f"[열기]({r['permalink']})" if r.get("permalink") else "-"
        lines.append(f"| {day} | {r.get('kind', '')} | {r.get('slug') or '-'} | "
                     + " | ".join(_fmt(_value(r, m)) for m in keys)
                     + f" | {r.get('date', '')} | {link} |")
    lines.append("")
    notes = [r for r in latest if r.get("note")]
    if notes:
        lines.append("## 참고(못 읽은 지표)")
        lines.append("")
        for r in notes:
            lines.append(f"- {r.get('slug') or r.get('media_id')} ({r.get('kind')}): {r['note']}")
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- 수집

def collect(client: InstagramClient, ig_user_id: str, queue_dir: Path, stats_dir: Path,
            now: datetime, log: Callable[[str], None]) -> int:
    has_insights: Optional[bool] = None
    try:
        info = client.debug_token()
    except ApiError as e:
        log(f"참고: 토큰 상세(debug_token) 조회 실패, 권한 확인 없이 진행: {e}")
    else:
        scopes = info.get("scopes")
        if scopes is not None:
            log(f"토큰 권한: {', '.join(sorted(scopes))}")
            has_insights = INSIGHTS_SCOPE in scopes
            log(f"인사이트 권한({INSIGHTS_SCOPE}): {'있음' if has_insights else '없음'}")

    acc = client.account_stats(ig_user_id)
    log(f"계정 @{acc.get('username', '?')}: 팔로워 {acc.get('followers_count')}, 게시물 {acc.get('media_count')}")

    media = {str(m["id"]): m for m in client.all_media(ig_user_id) if m.get("id")}
    index = posted_index(queue_dir)
    for mid in index:
        if mid not in media:
            try:
                media[mid] = client.media_stat_fields(mid)
                log(f"  목록에 없던 게시물 {mid}({index[mid][0]}) 를 따로 읽음")
            except ApiError as e:
                log(f"  게시물 {mid}({index[mid][0]}) 읽기 실패(삭제됐을 수 있음): {e}")
    log(f"게시물 {len(media)}개 집계")

    date = now.astimezone(ql.KST).strftime("%Y-%m-%d")
    stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows: List[dict] = []
    insights_denied = has_insights is False
    for mid, m in media.items():
        slug = index.get(mid, ("", ""))[0]
        row = {"date": date, "collected_at": stamp, "media_id": mid, "slug": slug,
               "kind": kind_of(m), "media_product_type": m.get("media_product_type", ""),
               "media_type": m.get("media_type", ""), "posted_at": m.get("timestamp", ""),
               "permalink": m.get("permalink", ""),
               "like_count": m.get("like_count", ""), "comments_count": m.get("comments_count", "")}
        if insights_denied:
            row["note"] = "인사이트 권한 없음"
        else:
            values, missing = fetch_insights(client, mid, metrics_for(m), log)
            row.update({k: v for k, v in values.items() if k in METRIC_COLUMNS})
            if missing:
                row["note"] = "못 읽음: " + ", ".join(missing)
        rows.append(row)

    stats_dir = Path(stats_dir)
    mpath, apath = stats_dir / MEDIA_CSV, stats_dir / ACCOUNT_CSV
    media_rows = merge_rows(read_csv(mpath), rows, ("date", "media_id"))
    acc_row = {"date": date, "collected_at": stamp, "username": acc.get("username", ""),
               "followers_count": acc.get("followers_count", ""), "follows_count": acc.get("follows_count", ""),
               "media_count": acc.get("media_count", ""),
               "insights_scope": {True: "yes", False: "no", None: "unknown"}[has_insights]}
    account_rows = merge_rows(read_csv(apath), [acc_row], ("date",))
    write_csv(mpath, MEDIA_COLUMNS, media_rows)
    write_csv(apath, ACCOUNT_COLUMNS, account_rows)
    (stats_dir / SUMMARY_MD).write_text(render_summary(media_rows, account_rows, now), encoding="utf-8")
    log(f"기록: {mpath}, {apath}, {stats_dir / SUMMARY_MD}")

    for kind in (KIND_CARD, KIND_REEL):
        n, avg = averages(latest_rows(media_rows), kind, ("views", "reach", "total_interactions"))
        log(f"  {kind} {n}개 평균: 조회 {_fmt(avg['views'], 1)}, 도달 {_fmt(avg['reach'], 1)}, "
            f"반응 {_fmt(avg['total_interactions'], 1)}")

    if insights_denied:
        log("\n확인 필요:")
        log(f"  - 토큰에 {INSIGHTS_SCOPE} 권한이 없어 조회수·도달을 못 읽었습니다(좋아요·댓글·팔로워만 기록).")
        log("    → SETUP.md 9단계를 권한 6개로 다시 하세요(ADR-005).")
        return EXIT_NO_INSIGHTS
    return EXIT_OK


def main(argv: Optional[List[str]] = None, log: Callable[[str], None] = print,
         client_factory=None, now: Optional[datetime] = None) -> int:
    p = argparse.ArgumentParser(description="@ilgo.gochim 조회수·반응 집계(읽기 전용)")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect", help="API 로 지표를 읽어 stats/ 에 기록")
    c.add_argument("--stats-dir", default=str(STATS_DIR))
    c.add_argument("--queue-dir", default=str(ql.QUEUE_DIR))
    s = sub.add_parser("summary", help="CSV 로 summary.md 만 다시 만들기(API 호출 없음)")
    s.add_argument("--stats-dir", default=str(STATS_DIR))
    args = p.parse_args(argv)
    now = now or datetime.now(timezone.utc)

    if args.cmd == "summary":
        d = Path(args.stats_dir)
        (d / SUMMARY_MD).write_text(render_summary(read_csv(d / MEDIA_CSV), read_csv(d / ACCOUNT_CSV), now),
                                    encoding="utf-8")
        log(f"다시 만듦: {d / SUMMARY_MD}")
        return EXIT_OK

    if client_factory is None:
        from publish import ConfigError, make_client  # 지연 import(테스트에서 가짜 주입)
    else:
        from publish import ConfigError
        make_client = client_factory
    try:
        client = make_client(log)
        uid = os.environ.get("IG_USER_ID", "").strip()
        if not uid:
            raise ConfigError("IG_USER_ID 가 설정되지 않았습니다(GitHub Secret)")
        return collect(client, uid, Path(args.queue_dir), Path(args.stats_dir), now, log)
    except ConfigError as e:
        log(f"설정 오류: {e}")
        return EXIT_CONFIG
    except ApiError as e:
        log(f"[실패] {e}")
        return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
