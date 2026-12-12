"""릴스(선택) 테스트: mp4 사양 확인, 게시 흐름(캐러셀 직후 릴스), 실패 기록, reel_only, 큐 도구, 영상 생성기.

실제 API 호출 없음. 영상 생성 통합 테스트는 ffmpeg 가 있을 때만 돈다.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

from helpers import CAPTION, TOKEN, UID, fake_mp4, make_item
from test_publish import ALWAYS_OK, BASE, Base, run_args
from test_queue_tool import SERIES, png_bytes

import ig_api
import make_reel as mr
import publish as pub
import queue_lib as ql
import queue_tool as qt

REEL = {"file": "reel.mp4", "share_to_feed": False}
SLUG = "2026-11-09-a"
NOW = "2026-11-09T07:18+09:00"


def posted(q: Path, slug: str = SLUG) -> dict:
    return json.loads((q / slug / "posted.json").read_text())


# ---------------------------------------------------------------- mp4 사양 확인

class Mp4ValidateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def item(self, reel=REEL, reel_bytes=None, **kw):
        make_item(self.q, SLUG, "2026-11-09T07:17+09:00", reel=reel, reel_bytes=reel_bytes, **kw)
        return ql.load_item(self.q / SLUG)

    def test_mp4_info(self):
        p = self.q / "x.mp4"
        p.write_bytes(fake_mp4(seconds=16.5))
        info = ql.mp4_info(p)
        self.assertAlmostEqual(info["duration"], 16.5)
        self.assertEqual([(t["handler"], t["codec"]) for t in info["tracks"]],
                         [("vide", "avc1"), ("soun", "mp4a")])
        self.assertEqual((info["tracks"][0]["width"], info["tracks"][0]["height"]), (1080, 1920))
        self.assertTrue(info["moov_before_mdat"])
        self.assertFalse(info["has_edit_list"])

    def test_not_mp4(self):
        p = self.q / "x.mp4"
        p.write_bytes(b"\xff\xd8 not a video")
        with self.assertRaises(ql.QueueError):
            ql.mp4_info(p)

    def test_ok(self):
        self.assertEqual(ql.validate_reel(self.item()), [])
        it = self.item()
        self.assertTrue(it.reel)
        self.assertEqual(it.reel_caption, CAPTION)

    def test_no_reel_is_fine(self):
        self.assertEqual(ql.validate_reel(self.item(reel=None)), [])

    def test_errors(self):
        cases = {
            "size": dict(reel_bytes=fake_mp4(1080, 1350)),
            "short": dict(reel_bytes=fake_mp4(seconds=2.0)),
            "long": dict(reel_bytes=fake_mp4(seconds=901)),
            "moov_last": dict(reel_bytes=fake_mp4(moov_first=False)),
            "codec": dict(reel_bytes=fake_mp4(video_codec="mp4v")),
            "name": dict(reel={"file": "릴스.mp4"}),
            "feed_type": dict(reel={"file": "reel.mp4", "share_to_feed": "yes"}),
            "caption": dict(reel={"file": "reel.mp4", "caption": "가" * 2201}),
        }
        for name, kw in cases.items():
            with self.subTest(name):
                with self.assertRaises(ql.QueueError):
                    ql.validate_reel(self.item(**kw))

    def test_missing_file(self):
        it = self.item(reel_bytes=b"")
        with self.assertRaises(ql.QueueError):
            ql.validate_reel(it, require_file=True)
        ql.validate_reel(it, require_file=False)

    def test_warnings(self):
        self.assertTrue(any("오디오" in w for w in ql.validate_reel(self.item(reel_bytes=fake_mp4(audio=False)))))
        self.assertTrue(any("편집 목록" in w for w in ql.validate_reel(self.item(reel_bytes=fake_mp4(edit_list=True)))))
        self.assertTrue(any("90초" in w for w in ql.validate_reel(self.item(reel_bytes=fake_mp4(seconds=120)))))

    def test_validate_item_includes_reel_unless_told(self):
        it = self.item(reel_bytes=fake_mp4(1080, 1350))
        with self.assertRaises(ql.QueueError):
            ql.validate_item(it)
        ql.validate_item(it, include_reel=False)

    def test_expected_content_types(self):
        self.assertEqual(ig_api.expected_content_types("https://x/queue/a/reel.mp4"), ("video/mp4",))
        self.assertIn("jpeg", ig_api.expected_content_types("https://x/queue/a/01.jpg"))


# ---------------------------------------------------------------- 게시 흐름

class ReelFlowTest(Base):
    def add(self, reel=REEL, reel_bytes=None, **kw):
        return make_item(self.q, SLUG, "2026-11-09T07:17+09:00", reel=reel, reel_bytes=reel_bytes, **kw)

    def reel_posts(self):
        return [p for m, path, p in self.fake.calls
                if m == "POST" and path == f"{UID}/media" and p.get("media_type") == "REELS"]

    def test_carousel_then_reel(self):
        self.add()
        self.assertEqual(self.run_cmd(now=NOW), 0, self.all_logs())
        seq = [(m, p, params.get("media_type")) for m, p, params in self.fake.calls]
        first_publish = next(i for i, s in enumerate(seq) if s[1] == f"{UID}/media_publish")
        reel_create = next(i for i, s in enumerate(seq) if s[2] == "REELS")
        self.assertLess(first_publish, reel_create)          # 캐러셀 게시 뒤에 릴스
        self.assertEqual(self.fake.count("POST", "media_publish"), 2)
        rp = self.reel_posts()[0]
        self.assertEqual(rp["video_url"], f"{BASE}/queue/{SLUG}/reel.mp4")
        self.assertEqual(rp["share_to_feed"], "false")
        self.assertEqual(rp["thumb_offset"], "1000")
        self.assertEqual(rp["caption"], CAPTION)
        # 릴스 컨테이너 FINISHED 확인 뒤에 게시
        reel_id = [cid for cid, c in self.fake.containers.items() if c["kind"] == "REELS"][0]
        idx_status = max(i for i, (m, p, _) in enumerate(seq) if p == reel_id)
        idx_pub = max(i for i, (m, p, _) in enumerate(seq) if p == f"{UID}/media_publish")
        self.assertLess(idx_status, idx_pub)
        rec = posted(self.q)
        self.assertEqual(rec["media_id"], "media5")                     # 캐러셀 기록 그대로
        self.assertEqual(rec["reel"]["status"], "published")
        self.assertEqual(rec["reel"]["container_id"], reel_id)
        self.assertTrue(rec["reel"]["permalink"].startswith("https://www.instagram.com/p/"))
        self.assertNotIn(TOKEN, self.all_logs())

    def test_share_to_feed_and_own_caption(self):
        self.add(reel={"file": "reel.mp4", "share_to_feed": True, "caption": "짧은 캡션 #읽고고침"})
        self.assertEqual(self.run_cmd(now=NOW), 0, self.all_logs())
        rp = self.reel_posts()[0]
        self.assertEqual(rp["share_to_feed"], "true")
        self.assertEqual(rp["caption"], "짧은 캡션 #읽고고침")

    def test_without_reel_unchanged(self):
        self.add(reel=None)
        self.assertEqual(self.run_cmd(now=NOW), 0)
        self.assertEqual(self.reel_posts(), [])
        self.assertNotIn("reel", posted(self.q))

    def assert_reel_failed_carousel_kept(self, rc):
        self.assertEqual(rc, 1)
        rec = posted(self.q)
        self.assertEqual(rec["media_id"], "media5")
        self.assertEqual(rec["reel"]["status"], "failed")
        self.assertIn("error", rec["reel"])
        out = self.all_logs()
        self.assertIn("릴스 실패(캐러셀은 게시됨", out)
        self.assertIn("reel_only", out)
        self.assertIn("확인 필요", out)
        self.assertNotIn(TOKEN, out)

    def test_reel_container_error_keeps_carousel(self):
        self.add()
        self.fake.default_status = "FINISHED"
        # 릴스 컨테이너 ID 는 car4 다음 → reel5? 캐러셀 게시가 media5 를 쓰므로 reel6
        self.fake.status_seq["reel6"] = ["ERROR"]
        rc = self.run_cmd(now=NOW)
        self.assertEqual(self.fake.count("POST", "media_publish"), 1)   # 릴스는 게시 안 누름
        self.assert_reel_failed_carousel_kept(rc)

    def test_reel_create_rejected_keeps_carousel(self):
        self.add()
        self.fake.fail["reel"] = (400, {"message": "(#10) Application does not have permission", "code": 10})
        self.assert_reel_failed_carousel_kept(self.run_cmd(now=NOW))

    def test_reel_publish_error_keeps_carousel(self):
        self.add()
        self.fake.fail["publish_reel"] = (400, {"message": "Media upload has failed", "code": 9007})
        self.assert_reel_failed_carousel_kept(self.run_cmd(now=NOW))

    def test_bad_video_url_stops_before_reel_container(self):
        self.add()
        args = run_args(queue_dir=str(self.q), now=NOW)
        rc = pub.cmd_run(args, self.log, client_factory=self.client_factory, poll_interval=0,
                         check_url=lambda u: (False, "HTTP 404") if u.endswith(".mp4") else (True, "ok"))
        self.assertEqual(self.reel_posts(), [])
        self.assert_reel_failed_carousel_kept(rc)
        self.assertIn("GitHub Pages", self.all_logs())

    def test_broken_reel_file_does_not_block_carousel(self):
        self.add(reel_bytes=fake_mp4(1080, 1350))
        rc = self.run_cmd(now=NOW)
        self.assertEqual(self.reel_posts(), [])
        self.assert_reel_failed_carousel_kept(rc)

    def test_carousel_failure_skips_reel(self):
        self.add()
        self.fake.fail["publish"] = (400, {"message": "limit", "code": 9})
        self.assertEqual(self.run_cmd(now=NOW), 1)
        self.assertEqual(self.reel_posts(), [])
        self.assertFalse((self.q / SLUG / "posted.json").exists())

    def test_reel_polls_until_finished(self):
        self.add()
        self.fake.status_seq["reel6"] = ["IN_PROGRESS", "IN_PROGRESS", "FINISHED"]
        self.assertEqual(self.run_cmd(now=NOW), 0, self.all_logs())
        self.assertEqual(self.fake.count("GET", "reel6"), 3)

    def test_reel_publish_timeout_but_actually_posted(self):
        self.add()
        self.fake.fail["publish_reel"] = (500, {"message": "temporary", "code": 2, "is_transient": True})
        self.fake.publish_side_effect_before_error = True
        self.assertEqual(self.run_cmd(now=NOW), 0, self.all_logs())
        rec = posted(self.q)
        self.assertEqual(rec["reel"]["status"], "published")
        # 캐러셀 1번(부작용 포함 2건 기록) + 릴스 1번: 릴스 게시를 다시 누르지 않음
        self.assertEqual(sum(1 for m, p, _ in self.fake.calls if p == f"{UID}/media_publish"), 2)

    def test_carousel_dedupe_ignores_reels_with_same_caption(self):
        """같은 캡션의 릴스가 계정에 있어도 캐러셀을 '이미 게시됨'으로 착각하지 않는다."""
        self.add()
        self.fake.recent = [{"id": "r1", "caption": CAPTION, "media_product_type": "REELS",
                             "permalink": "https://www.instagram.com/reel/r1/", "timestamp": "t"}]
        self.assertEqual(self.run_cmd(now=NOW), 0, self.all_logs())
        rec = posted(self.q)
        self.assertNotIn("recovered", rec)                    # 캐러셀은 실제로 게시
        self.assertEqual(rec["reel"]["media_id"], "r1")       # 릴스는 계정의 것으로 복구
        self.assertTrue(rec["reel"]["recovered"])
        self.assertEqual(self.reel_posts(), [])

    def test_rerun_after_reel_failure_does_not_retry_automatically(self):
        self.add()
        self.fake.fail["reel"] = (400, {"message": "bad", "code": 100})
        self.run_cmd(now=NOW)
        self.fake.calls.clear()
        self.assertEqual(self.run_cmd(now="2026-11-09T09:18+09:00"), 0)
        self.assertEqual(self.fake.calls, [])

    def test_reel_only_retries_reel(self):
        self.add()
        self.fake.fail["reel"] = (400, {"message": "bad", "code": 100})
        self.fake.fail_times["reel"] = 1
        self.run_cmd(now=NOW)
        self.assertEqual(posted(self.q)["reel"]["status"], "failed")
        self.fake.calls.clear()
        self.assertEqual(self.run_cmd(slug=SLUG, reel_only=True, now="2026-11-09T10:00+09:00"), 0, self.all_logs())
        self.assertEqual(sum(1 for _, _, p in self.fake.calls if p.get("is_carousel_item")), 0)
        self.assertEqual(sum(1 for _, _, p in self.fake.calls if p.get("media_type") == "CAROUSEL"), 0)
        self.assertEqual(len(self.reel_posts()), 1)
        rec = posted(self.q)
        self.assertEqual(rec["reel"]["status"], "published")
        self.assertEqual(rec["media_id"], "media5")

    def test_reel_only_refuses_before_carousel(self):
        self.add()
        self.assertEqual(self.run_cmd(slug=SLUG, reel_only=True, now=NOW), 1)
        self.assertEqual(self.fake.calls, [])
        self.assertIn("캐러셀이 아직", self.all_logs())

    def test_reel_only_noop_when_done(self):
        self.add()
        self.run_cmd(now=NOW)
        self.fake.calls.clear()
        self.assertEqual(self.run_cmd(slug=SLUG, reel_only=True, now=NOW), 0)
        self.assertEqual(self.fake.calls, [])

    def test_reel_only_without_reel(self):
        self.add(reel=None, posted={"media_id": "m1", "permalink": "p"})
        self.assertEqual(self.run_cmd(slug=SLUG, reel_only=True, now=NOW), 1)
        self.assertEqual(self.fake.calls, [])

    def test_slug_rerun_hints_reel_only(self):
        self.add(posted={"media_id": "m1", "permalink": "p"})
        self.assertEqual(self.run_cmd(slug=SLUG, now=NOW), 0)
        self.assertEqual(self.fake.calls, [])
        self.assertIn("reel_only", self.all_logs())

    def test_dry_run_describes_reel_and_checks_url(self):
        self.add()
        seen = []

        def check(u):
            seen.append(u)
            return True, "ok"

        def boom(log):
            raise AssertionError("dry-run 에서 API 클라이언트를 만들면 안 됨")
        args = run_args(queue_dir=str(self.q), dry_run=True, check_urls=True, now=NOW)
        self.assertEqual(pub.cmd_run(args, self.log, client_factory=boom, check_url=check), 0, self.all_logs())
        self.assertIn(f"{BASE}/queue/{SLUG}/reel.mp4", seen)
        out = self.all_logs()
        self.assertIn("REELS 컨테이너", out)
        self.assertIn("피드에도 노출(share_to_feed): 아니오", out)

    def test_dry_run_flags_broken_reel(self):
        self.add(reel_bytes=fake_mp4(seconds=1))
        args = run_args(queue_dir=str(self.q), dry_run=True, now=NOW)
        self.assertEqual(pub.cmd_run(args, self.log, client_factory=None, check_url=ALWAYS_OK), 1)
        self.assertIn("릴스 검사 실패", self.all_logs())

    def test_reel_only_dry_run(self):
        self.add(posted={"media_id": "m1", "permalink": "p"})
        args = run_args(queue_dir=str(self.q), dry_run=True, slug=SLUG, reel_only=True, now=NOW)
        self.assertEqual(pub.cmd_run(args, self.log, client_factory=None, check_url=ALWAYS_OK), 0)
        self.assertIn("릴스만", self.all_logs())

    def test_cli_reel_only_requires_slug(self):
        self.assertEqual(pub.main(["run", "--reel-only", "--dry-run"]), 2)


# ---------------------------------------------------------------- 큐 도구

class QueueToolReelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.q = self.root / "queue"
        self.q.mkdir()
        self.series = self.root / "series.md"
        self.series.write_text(SERIES, encoding="utf-8")
        self.mp4 = self.root / "reel.mp4"
        self.mp4.write_bytes(fake_mp4())
        self.logs = []
        self.dir = self.q / "2026-11-09-t-1"

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, **kw):
        d = dict(series=str(self.series), part=1, images=None, slug="2026-11-09-t-1",
                 at="2026-11-09 07:17", quality=90, reel=None, no_reel=False, reel_share_to_feed=None)
        d.update(kw)
        return qt.cmd_add(Namespace(**d), queue_dir=self.q, log=self.logs.append)

    def data(self):
        return json.loads((self.dir / "post.json").read_text())

    def force_approve(self):
        d = self.data()
        d["approved"] = True
        (self.dir / "post.json").write_text(json.dumps(d, ensure_ascii=False))

    def test_attach_keep_change_remove(self):
        self.assertEqual(self.add(reel=str(self.mp4)), 0)
        reel = self.data()["reel"]
        self.assertEqual(reel["file"], "reel.mp4")
        self.assertFalse(reel["share_to_feed"])
        self.assertEqual(len(reel["sha256"]), 64)
        self.assertTrue((self.dir / "reel.mp4").exists())

        self.force_approve()
        self.add(reel=str(self.mp4))                       # 같은 영상: 승인 유지
        self.assertTrue(self.data()["approved"])
        self.add()                                         # --reel 없음: 기존 유지
        self.assertTrue(self.data()["approved"])
        self.assertIn("reel", self.data())

        self.add(reel_share_to_feed=True)                  # 피드 노출 변경: 승인 해제
        self.assertTrue(self.data()["reel"]["share_to_feed"])
        self.assertFalse(self.data()["approved"])

        self.force_approve()
        self.mp4.write_bytes(fake_mp4(seconds=12))         # 영상이 바뀜: 승인 해제
        self.add(reel=str(self.mp4))
        self.assertFalse(self.data()["approved"])
        self.assertTrue(self.data()["reel"]["share_to_feed"])   # 설정은 이어받음

        self.add(no_reel=True)
        self.assertNotIn("reel", self.data())
        self.assertFalse((self.dir / "reel.mp4").exists())

    def test_rejects_bad_video(self):
        self.mp4.write_bytes(fake_mp4(1080, 1350))
        with self.assertRaises(ql.QueueError):
            self.add(reel=str(self.mp4))
        self.assertFalse((self.dir / "reel.mp4").exists())

    def test_list_shows_reel_state(self):
        self.add(reel=str(self.mp4))
        out = []
        qt.cmd_list(Namespace(), queue_dir=self.q, log=out.append)
        self.assertIn("릴스 준비", out[0])
        (self.dir / "posted.json").write_text(json.dumps({"media_id": "m", "reel": {"status": "failed"}}))
        out = []
        qt.cmd_list(Namespace(), queue_dir=self.q, log=out.append)
        self.assertIn("릴스 실패", out[0])


# ---------------------------------------------------------------- 영상 생성기

class MakeReelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def cards(self, n=7, size=(1080, 1350)):
        d = self.root / "cards"
        d.mkdir(exist_ok=True)
        for i in range(1, n + 1):
            (d / f"{i:02d}.png").write_bytes(png_bytes(*size))
        return d

    def test_parse_plan(self):
        self.assertEqual(mr.parse_plan(mr.DEFAULT_PLAN), [(1, 2.5), (2, 5.0), (4, 5.0), (7, 4.0)])
        total = sum(d for _, d in mr.parse_plan(mr.DEFAULT_PLAN))
        self.assertTrue(mr.TOTAL_MIN <= total <= mr.TOTAL_MAX)
        for bad in ("", "1", "x:2", "0:2", "1:30", "1:1,2:1"):
            with self.subTest(bad):
                with self.assertRaises(mr.ReelError):
                    mr.parse_plan(bad)

    def test_plan_warnings(self):
        self.assertEqual(mr.plan_warnings(mr.parse_plan(mr.DEFAULT_PLAN)), [])
        self.assertTrue(mr.plan_warnings(mr.parse_plan("2:3,4:3")))

    def test_png_helpers(self):
        d = self.cards(1)
        self.assertEqual(mr.png_size(d / "01.png"), (1080, 1350))
        self.assertEqual(mr.png_corner_color(d / "01.png"), "#FFE45C")

    def test_resolve_cards_checks_size_and_presence(self):
        d = self.cards(3)
        with self.assertRaises(mr.ReelError):
            mr.resolve_cards(d, [(7, 3.0)])
        (d / "02.png").write_bytes(png_bytes(1080, 1080))
        with self.assertRaises(mr.ReelError):
            mr.resolve_cards(d, [(2, 3.0)])

    def test_command_has_instagram_spec(self):
        cmd = mr.build_command("ffmpeg", [Path("01.png"), Path("02.png")], [2.5, 5], "#0E0E0E", Path("o.mp4"))
        joined = " ".join(cmd)
        for frag in ("libx264", "yuv420p", "-r 30", "+cgop", "-c:a aac", "-ar 48000", "anullsrc",
                     "+faststart", "-use_editlist 0", "pad=1080:1920:0:285:color=#0E0E0E", "concat=n=2",
                     "-t 7.5"):
            self.assertIn(frag, joined)
        self.assertNotIn("drawtext", joined)   # 카드 문구 외 글자 없음

    def test_end_to_end_with_ffmpeg(self):
        try:
            ff = mr.find_ffmpeg()
        except mr.ReelError:
            self.skipTest("ffmpeg 없음")
        d = self.cards(7)
        out = self.root / "reel.mp4"
        res = mr.make_reel(d, out, "1:1.5,2:1.5", ffmpeg=ff, log=lambda m: None)
        self.assertAlmostEqual(res["duration"], 3.0, delta=0.25)
        info = ql.mp4_info(out)
        self.assertTrue(info["moov_before_mdat"])
        self.assertFalse(info["has_edit_list"])
        self.assertEqual({t["handler"] for t in info["tracks"]}, {"vide", "soun"})


if __name__ == "__main__":
    unittest.main()
