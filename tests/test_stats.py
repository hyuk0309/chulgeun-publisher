"""조회수 집계(stats.py, ADR-005) 테스트. 가짜 Graph API, 읽기 전용 확인."""
from __future__ import annotations

import csv
import json
import os
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timezone
from pathlib import Path

from helpers import TOKEN, UID  # noqa: F401  (sys.path 설정 포함)

import stats  # noqa: E402
from ig_api import InstagramClient, parse_insights, token_health  # noqa: E402

CARD = {"id": "c1", "media_type": "CAROUSEL_ALBUM", "media_product_type": "FEED",
        "permalink": "https://www.instagram.com/p/c1/", "timestamp": "2026-12-17T22:18:22+0000",
        "like_count": 3, "comments_count": 1, "caption": "카드"}
REEL = {"id": "r1", "media_type": "VIDEO", "media_product_type": "REELS",
        "permalink": "https://www.instagram.com/reel/r1/", "timestamp": "2026-12-17T22:19:06+0000",
        "like_count": 5, "comments_count": 0, "caption": "릴스"}
OLD = {"id": "c0", "media_type": "CAROUSEL_ALBUM", "media_product_type": "FEED",
       "permalink": "https://www.instagram.com/p/c0/", "timestamp": "2026-11-06T22:00:00+0000",
       "like_count": 2, "comments_count": 0}
HIDDEN_REEL = {"id": "r2", "media_type": "VIDEO", "media_product_type": "REELS",
               "permalink": "https://www.instagram.com/reel/r2/", "timestamp": "2026-12-15T22:19:00+0000",
               "like_count": 1, "comments_count": 0}

VALUES = {
    "c1": {"views": 40, "reach": 30, "saved": 2, "likes": 3, "comments": 1, "shares": 0,
           "total_interactions": 6, "follows": 0, "profile_visits": 1},
    "c0": {"views": 10, "reach": 8, "saved": 0, "likes": 2, "comments": 0, "shares": 0,
           "total_interactions": 2, "follows": 0, "profile_visits": 0},
    "r1": {"views": 200, "reach": 150, "saved": 1, "likes": 5, "comments": 0, "shares": 2,
           "total_interactions": 8, "ig_reels_avg_watch_time": 4200,
           "ig_reels_video_view_total_time": 840000},
    "r2": {"views": 90, "reach": 70, "saved": 0, "likes": 1, "comments": 0, "shares": 0,
           "total_interactions": 1, "ig_reels_avg_watch_time": 3000,
           "ig_reels_video_view_total_time": 270000},
}


class FakeStatsGraph:
    """GET 만 받는 가짜. POST·DELETE 가 오면 테스트 실패(쓰기 동작 금지)."""

    def __init__(self):
        self.calls = []
        self.scopes = ["pages_show_list", "pages_read_engagement", "instagram_basic",
                       "instagram_content_publish", "business_management", "instagram_manage_insights"]
        self.listed = [CARD, REEL, OLD]          # r2 는 목록에 없음(posted.json 으로만 앎)
        self.unsupported = {"reels_skip_rate"}   # 이 지표를 요청하면 code 100
        self.page_size_split = True

    def __call__(self, method, url, params):
        assert method == "GET", f"쓰기 호출 금지: {method} {url}"
        path = url.split("graph.facebook.com/", 1)[1].split("/", 1)[1]
        self.calls.append((method, path, {k: v for k, v in params.items() if k != "access_token"}))
        assert params.get("access_token") == TOKEN
        if path == "debug_token":
            return 200, {"data": {"type": "PAGE", "is_valid": True, "expires_at": 0, "scopes": self.scopes}}
        if path == UID:
            return 200, {"id": UID, "username": "ilgo.gochim", "followers_count": 7,
                         "follows_count": 3, "media_count": 4}
        if path == f"{UID}/media":
            if self.page_size_split and "after" not in params:
                return 200, {"data": self.listed[:2],
                             "paging": {"cursors": {"after": "CUR"}, "next": "https://graph.facebook.com/next"}}
            if self.page_size_split:
                assert params["after"] == "CUR"
                return 200, {"data": self.listed[2:], "paging": {"cursors": {"before": "X"}}}
            return 200, {"data": self.listed}
        if path.endswith("/insights"):
            mid = path.split("/")[0]
            if "instagram_manage_insights" not in self.scopes:
                return 403, {"error": {"message": "(#10) Application does not have permission for this action",
                                       "code": 10}}
            metrics = params["metric"].split(",")
            bad = [m for m in metrics if m in self.unsupported]
            if bad:
                return 400, {"error": {"message": f"(#100) metric[0] must be one of the following values: ...",
                                       "code": 100}}
            data = [{"name": m, "period": "lifetime", "values": [{"value": VALUES[mid].get(m, 0)}]}
                    for m in metrics]
            return 200, {"data": data}
        if path == "r2":
            return 200, dict(HIDDEN_REEL)
        return 404, {"error": {"message": f"unknown {path}", "code": 803}}


def write_posted(qdir: Path, slug: str, media_id: str, reel_id: str = None):
    d = qdir / slug
    d.mkdir(parents=True)
    rec = {"slug": slug, "media_id": media_id, "permalink": "x"}
    if reel_id:
        rec["reel"] = {"status": "published", "media_id": reel_id, "share_to_feed": False}
    (d / "posted.json").write_text(json.dumps(rec), encoding="utf-8")


class StatsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.qdir, self.sdir = root / "queue", root / "stats"
        write_posted(self.qdir, "2026-12-18-ilgo-acq-3", "c1", "r1")
        write_posted(self.qdir, "2026-12-16-ilgo-acq-2", "cX", "r2")   # cX 는 계정에 없음(삭제 가정)
        self.fake = FakeStatsGraph()
        self.client = InstagramClient(TOKEN, transport=self.fake, sleep=lambda s: None, log=lambda m: None)
        self.logs = []
        self.now = datetime(2026, 12, 19, 12, 7, tzinfo=timezone.utc)   # 21:07 KST

    def tearDown(self):
        self.tmp.cleanup()

    def run_collect(self, now=None):
        return stats.collect(self.client, UID, self.qdir, self.sdir, now or self.now, self.logs.append)

    def rows(self):
        with (self.sdir / stats.MEDIA_CSV).open(encoding="utf-8") as f:
            return {r["media_id"]: r for r in csv.DictReader(f)}

    def test_collects_all_media_including_unlisted_reel(self):
        self.assertEqual(self.run_collect(), stats.EXIT_OK)
        rows = self.rows()
        self.assertEqual(set(rows), {"c1", "r1", "c0", "r2"})
        self.assertEqual(rows["r1"]["kind"], stats.KIND_REEL)
        self.assertEqual(rows["r1"]["slug"], "2026-12-18-ilgo-acq-3")
        self.assertEqual(rows["c1"]["kind"], stats.KIND_CARD)
        self.assertEqual(rows["c0"]["slug"], "")            # 큐 밖(수동) 게시물도 집계
        self.assertEqual(rows["r2"]["views"], "90")
        self.assertEqual(rows["r1"]["ig_reels_avg_watch_time"], "4200")
        self.assertEqual(rows["c1"]["date"], "2026-12-19")  # KST 날짜
        self.assertTrue(any("cX" in m and "실패" in m for m in self.logs))

    def test_only_get_calls(self):
        self.run_collect()
        self.assertTrue(self.fake.calls)
        self.assertTrue(all(m == "GET" for m, _, _ in self.fake.calls))

    def test_unsupported_metric_does_not_fail_all(self):
        self.run_collect()
        r1 = self.rows()["r1"]
        self.assertEqual(r1["views"], "200")
        self.assertEqual(r1["reach"], "150")
        self.assertEqual(r1["reels_skip_rate"], "")
        self.assertIn("reels_skip_rate", r1["note"])
        self.assertEqual(self.rows()["c1"]["note"], "")    # 카드뉴스는 한 번에 성공

    def test_reel_and_feed_metric_sets(self):
        self.run_collect()
        reqs = {}
        for _, p, q in self.fake.calls:
            if p.endswith("/insights"):
                reqs.setdefault(p.split("/")[0], q["metric"])   # 첫 요청(한꺼번에)
        self.assertIn("ig_reels_avg_watch_time", reqs["r1"])
        self.assertIn("follows", reqs["c1"])
        self.assertNotIn("ig_reels_avg_watch_time", reqs["c1"])
        self.assertNotIn("impressions", ",".join(reqs.values()))
        self.assertNotIn("plays", ",".join(reqs.values()))

    def test_without_insights_scope_records_basic_and_exits_3(self):
        self.fake.scopes = [s for s in self.fake.scopes if s != "instagram_manage_insights"]
        self.assertEqual(self.run_collect(), stats.EXIT_NO_INSIGHTS)
        rows = self.rows()
        self.assertEqual(rows["c1"]["like_count"], "3")
        self.assertEqual(rows["c1"]["views"], "")
        self.assertEqual(rows["c1"]["note"], "인사이트 권한 없음")
        self.assertFalse(any(p.endswith("/insights") for _, p, _ in self.fake.calls))
        summary = (self.sdir / stats.SUMMARY_MD).read_text(encoding="utf-8")
        self.assertIn("instagram_manage_insights", summary)
        with (self.sdir / stats.ACCOUNT_CSV).open(encoding="utf-8") as f:
            acc = list(csv.DictReader(f))
        self.assertEqual(acc[0]["followers_count"], "7")
        self.assertEqual(acc[0]["insights_scope"], "no")

    def test_same_day_rerun_replaces_and_next_day_appends(self):
        self.run_collect()
        self.run_collect()
        with (self.sdir / stats.MEDIA_CSV).open(encoding="utf-8") as f:
            self.assertEqual(len(list(csv.DictReader(f))), 4)
        self.run_collect(datetime(2026, 12, 20, 12, 7, tzinfo=timezone.utc))
        with (self.sdir / stats.MEDIA_CSV).open(encoding="utf-8") as f:
            self.assertEqual(len(list(csv.DictReader(f))), 8)
        with (self.sdir / stats.ACCOUNT_CSV).open(encoding="utf-8") as f:
            self.assertEqual([r["date"] for r in csv.DictReader(f)], ["2026-12-19", "2026-12-20"])

    def test_summary_compares_reels_and_cards(self):
        self.run_collect()
        md = (self.sdir / stats.SUMMARY_MD).read_text(encoding="utf-8")
        self.assertIn("## 릴스 vs 카드뉴스", md)
        # 카드뉴스 평균 조회 (40+10)/2 = 25.0, 릴스 (200+90)/2 = 145.0, 릴스 평균 시청 3.6초
        card_line = next(l for l in md.splitlines() if l.startswith("| 카드뉴스 | 2 |"))
        reel_line = next(l for l in md.splitlines() if l.startswith("| 릴스 | 2 |"))
        self.assertIn("| 25.0 |", card_line)
        self.assertIn("| 145.0 |", reel_line)
        self.assertTrue(reel_line.endswith("| 3.6 |"))
        self.assertIn("### 같은 편 카드뉴스 vs 릴스", md)
        self.assertIn("| 2026-12-18-ilgo-acq-3 | 40 | 200 |", md)
        self.assertIn("팔로워: **7**", md)

    def test_summary_command_offline(self):
        self.run_collect()
        (self.sdir / stats.SUMMARY_MD).unlink()
        n = len(self.fake.calls)
        rc = stats.main(["summary", "--stats-dir", str(self.sdir)], log=lambda m: None, now=self.now)
        self.assertEqual(rc, 0)
        self.assertTrue((self.sdir / stats.SUMMARY_MD).exists())
        self.assertEqual(len(self.fake.calls), n)

    def test_transient_error_fails_run(self):
        orig = self.fake.__call__

        def flaky(method, url, params):
            if url.endswith("/insights"):
                return 500, {"error": {"message": "temporary", "code": 2, "is_transient": True}}
            return orig(method, url, params)
        client = InstagramClient(TOKEN, transport=flaky, sleep=lambda s: None, log=lambda m: None)
        argv = ["collect", "--stats-dir", str(self.sdir), "--queue-dir", str(self.qdir)]
        with mock.patch.dict(os.environ, {"IG_USER_ID": UID}):
            rc = stats.main(argv, log=self.logs.append, client_factory=lambda log: client, now=self.now)
        self.assertEqual(rc, stats.EXIT_FAIL)
        self.assertFalse((self.sdir / stats.MEDIA_CSV).exists())   # 반쪽 기록을 남기지 않음

    def test_missing_user_id_is_config_error(self):
        with mock.patch.dict(os.environ, {"IG_USER_ID": ""}):
            rc = stats.main(["collect", "--stats-dir", str(self.sdir)], log=self.logs.append,
                            client_factory=lambda log: self.client, now=self.now)
        self.assertEqual(rc, stats.EXIT_CONFIG)

    def test_token_not_in_logs(self):
        self.run_collect()
        self.assertFalse(any(TOKEN in m for m in self.logs))


class PureTest(unittest.TestCase):
    def test_parse_insights_both_shapes(self):
        body = {"data": [{"name": "views", "values": [{"value": 12}]},
                         {"name": "reach", "total_value": {"value": 9}},
                         {"name": "weird", "values": [{"value": {"a": 1}}]}]}
        self.assertEqual(parse_insights(body), {"views": 12, "reach": 9})

    def test_kind_of(self):
        self.assertEqual(stats.kind_of(REEL), stats.KIND_REEL)
        self.assertEqual(stats.kind_of(CARD), stats.KIND_CARD)
        self.assertEqual(stats.kind_of({"media_type": "IMAGE", "media_product_type": "FEED"}), stats.KIND_OTHER)

    def test_token_health_notes_insights_scope_without_problem(self):
        info = {"type": "PAGE", "is_valid": True, "expires_at": 0,
                "scopes": ["instagram_basic", "instagram_content_publish", "pages_read_engagement"]}
        bad, notes = token_health(info, 0)
        self.assertEqual(bad, [])
        self.assertTrue(any("인사이트 권한" in n and "없음" in n for n in notes))


if __name__ == "__main__":
    unittest.main()
