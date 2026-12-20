"""Like / dislike feedback tests: payload shape, durable queue, sender
(success / failure / backoff / placeholder), Not For Me dislike, Like
does not pause/save, refill + logon-apply sending, and a real local
HTTP server receiving the POST end to end."""
import io
import json
import random
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import wallpaper as wp  # noqa: E402


class TempDataMixin:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._saved = (wp.DATA_DIR, wp.QUEUE_DIR, wp.QUEUE_MANIFEST,
                       wp.CURRENT_PATH, wp.HISTORY_PATH, wp.LOCK_PATH,
                       wp.STATE_PATH, wp.BLOCKLIST_PATH, wp.FAVORITES_DIR,
                       wp.FEEDBACK_QUEUE_PATH, wp.FEEDBACK_HISTORY_PATH,
                       wp.CONFIG_PATH, wp.LOG_PATH)
        wp.DATA_DIR = root / "data"
        wp.QUEUE_DIR = wp.DATA_DIR / "queue"
        wp.QUEUE_MANIFEST = wp.DATA_DIR / "queue.json"
        wp.CURRENT_PATH = wp.DATA_DIR / "current.json"
        wp.HISTORY_PATH = wp.DATA_DIR / "history.json"
        wp.LOCK_PATH = wp.DATA_DIR / ".lock"
        wp.STATE_PATH = wp.DATA_DIR / "state.json"
        wp.BLOCKLIST_PATH = wp.DATA_DIR / "blocklist.json"
        wp.FEEDBACK_QUEUE_PATH = wp.DATA_DIR / "feedback-queue.json"
        wp.FEEDBACK_HISTORY_PATH = wp.DATA_DIR / "feedback-history.json"
        wp.FAVORITES_DIR = root / "Favorites"
        wp.CONFIG_PATH = root / "config.json"
        wp.LOG_PATH = wp.DATA_DIR / "wallpaper.log"
        wp.QUEUE_DIR.mkdir(parents=True)
        self.cfg = dict(wp.DEFAULT_CONFIG, download_pause_seconds=0,
                        day_night_enabled=False,
                        feed_url="FEED_URL_TO_BE_SET",
                        feedback_url="FEEDBACK_URL_TO_BE_SET",
                        feedback_key="")

    def tearDown(self):
        (wp.DATA_DIR, wp.QUEUE_DIR, wp.QUEUE_MANIFEST,
         wp.CURRENT_PATH, wp.HISTORY_PATH, wp.LOCK_PATH,
         wp.STATE_PATH, wp.BLOCKLIST_PATH, wp.FAVORITES_DIR,
         wp.FEEDBACK_QUEUE_PATH, wp.FEEDBACK_HISTORY_PATH,
         wp.CONFIG_PATH, wp.LOG_PATH) = self._saved
        self.tmp.cleanup()

    def queue_item(self, key, category="anime"):
        name = f"wp-{key}.jpg"
        (wp.QUEUE_DIR / name).write_bytes(b"x" * 1000)
        return {"id": key, "key": key,
                "pin_url": f"https://www.pinterest.com/pin/{key}/",
                "url": f"https://i/{key}.jpg", "category": category,
                "source": category, "width": 1920, "height": 1080,
                "luminance": 0.2, "file": name}

    def set_current(self, key="aaa", category="anime"):
        item = self.queue_item(key, category)
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [item])
        assert wp.apply_next(self.cfg, setter=lambda p: True)
        return item


class FakeResponse:
    def __init__(self, status=201):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        return b"{}"


class PayloadAndQueueTests(TempDataMixin, unittest.TestCase):
    def test_payload_shape_exact_keys_and_timestamp_offset(self):
        self.set_current("pin42", category="cars")
        now = datetime(2026, 12, 19, 17, 0, 0,
                       tzinfo=timezone(timedelta(hours=5, minutes=30)))
        payload = wp.like_current(now_dt=now)
        self.assertEqual(list(payload.keys()),
                         ["id", "category", "tags", "pin_url",
                          "verdict", "ts"])
        self.assertEqual(payload["id"], "pin42")
        self.assertEqual(payload["tags"], [])
        self.assertEqual(payload["category"], "cars")
        self.assertEqual(payload["pin_url"],
                         "https://www.pinterest.com/pin/pin42/")
        self.assertEqual(payload["verdict"], "like")
        parsed = datetime.fromisoformat(payload["ts"])
        self.assertIsNotNone(parsed.tzinfo)  # local offset present
        # Same instant, expressed in this machine's local offset.
        self.assertEqual(parsed, now)
        self.assertEqual(parsed.utcoffset(),
                         now.astimezone().utcoffset())
        # Nothing personal / no paths anywhere in the payload.
        blob = json.dumps(payload).lower()
        for banned in ("hostname", "username", "c:\\", "/home/", ".jpg"):
            self.assertNotIn(banned, blob)

    def test_queue_append_persists_and_history_counts(self):
        self.set_current("aaa")
        wp.like_current()
        wp.record_feedback("dislike")
        # Durable on disk, survives a fresh read (restart).
        on_disk = json.loads(
            wp.FEEDBACK_QUEUE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(on_disk), 2)
        self.assertEqual(wp.pending_feedback_count(), 2)
        counts = wp.feedback_counts()
        self.assertEqual((counts["liked"], counts["disliked"],
                          counts["sent"], counts["pending"]),
                         (1, 1, 0, 2))

    def test_no_current_no_feedback_and_bad_verdict(self):
        self.assertIsNone(wp.like_current())
        self.assertEqual(wp.pending_feedback_count(), 0)
        with self.assertRaises(ValueError):
            wp.record_feedback("meh")

    def test_corrupt_queue_file_tolerated(self):
        wp.FEEDBACK_QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)
        wp.FEEDBACK_QUEUE_PATH.write_text("{corrupt")
        self.assertEqual(wp.load_feedback_queue(), [])
        wp.FEEDBACK_QUEUE_PATH.write_text('{"not": "a list"}')
        self.assertEqual(wp.pending_feedback_count(), 0)

    def test_like_does_not_pause_save_or_change(self):
        self.set_current("aaa")
        nxt = self.queue_item("bbb")
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [nxt])
        self.assertIsNotNone(wp.like_current())
        self.assertFalse(wp.is_paused())
        self.assertFalse(wp.FAVORITES_DIR.exists())
        self.assertEqual([i["key"] for i in wp.load_queue()], ["bbb"])
        current = wp.read_json(wp.CURRENT_PATH, {})
        self.assertEqual(current["id"], "aaa")

    def test_keep_counts_as_like(self):
        self.set_current("aaa")
        saved = wp.keep_current()
        self.assertIsNotNone(saved)
        self.assertTrue(wp.is_paused())
        queue = wp.load_feedback_queue()
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue[0]["verdict"], "like")
        self.assertEqual(queue[0]["id"], "aaa")

    def test_tags_carried_from_current(self):
        item = self.queue_item("aaa")
        item["tags"] = ["dark", "city"]
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [item])
        self.assertTrue(wp.apply_next(self.cfg, setter=lambda p: True))
        payload = wp.like_current()
        self.assertEqual(payload["tags"], ["dark", "city"])

    def test_not_for_me_records_dislike_and_replaces(self):
        self.set_current("aaa")
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [self.queue_item("bbb")])
        self.assertTrue(wp.not_for_me(self.cfg, setter=lambda p: True))
        queue = wp.load_feedback_queue()
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue[0]["verdict"], "dislike")
        self.assertEqual(queue[0]["id"], "aaa")
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "bbb")


class SenderTests(TempDataMixin, unittest.TestCase):
    def configured(self, **over):
        cfg = dict(self.cfg, feedback_url="https://feedback.example/hook")
        cfg.update(over)
        return cfg

    def test_placeholder_is_queue_only_no_network(self):
        self.set_current("aaa")
        wp.like_current()

        def boom(request, timeout=None):
            raise AssertionError("network must not be touched")
        cfg = dict(self.cfg, feedback_url="FEEDBACK_URL_TO_BE_SET")
        self.assertEqual(
            wp.send_pending_feedback(cfg, opener=boom), 0)
        self.assertEqual(wp.pending_feedback_count(), 1)
        cfg = dict(self.cfg, feedback_url="")
        self.assertEqual(wp.send_pending_feedback(cfg, opener=boom), 0)
        self.assertEqual(wp.pending_feedback_count(), 1)

    def test_http_non_localhost_refused(self):
        self.set_current("aaa")
        wp.like_current()
        cfg = dict(self.cfg, feedback_url="http://example.com/hook")
        self.assertEqual(wp.send_pending_feedback(
            cfg, opener=lambda r, timeout=None: FakeResponse()), 0)
        self.assertEqual(wp.pending_feedback_count(), 1)

    def test_send_success_clears_queue_marks_history_key_header(self):
        self.set_current("aaa")
        wp.like_current()
        wp.record_feedback("dislike")
        sent = []

        def opener(request, timeout=None):
            sent.append((request.full_url, request.get_method(),
                         dict(request.header_items()),
                         json.loads(request.data.decode())))
            return FakeResponse(201)
        cfg = self.configured(feedback_key="public-insert-only-key")
        self.assertEqual(wp.send_pending_feedback(cfg, opener=opener), 2)
        self.assertEqual(wp.pending_feedback_count(), 0)
        self.assertEqual(wp.feedback_counts()["sent"], 2)
        for url, method, headers, body in sent:
            self.assertEqual(method, "POST")
            self.assertEqual(list(body.keys()),
                             list(wp.FEEDBACK_PAYLOAD_KEYS))
            self.assertNotIn("_qid", body)  # local fields stripped
            # urllib capitalises header names.
            self.assertEqual(headers.get("X-feedback-key"),
                             "public-insert-only-key")
            self.assertEqual(headers.get("Content-type"),
                             "application/json")

    def test_no_key_no_header(self):
        self.set_current("aaa")
        wp.like_current()
        seen = {}

        def opener(request, timeout=None):
            seen.update(dict(request.header_items()))
            return FakeResponse(200)
        self.assertEqual(wp.send_pending_feedback(
            self.configured(), opener=opener), 1)
        self.assertNotIn("X-feedback-key", seen)

    def test_send_failure_keeps_queue_backoff_then_retry(self):
        self.set_current("aaa")
        wp.like_current()
        calls = []

        def failing(request, timeout=None):
            calls.append(1)
            raise OSError("offline")
        cfg = self.configured()
        self.assertEqual(wp.send_pending_feedback(
            cfg, opener=failing, now_epoch=1000.0), 0)
        entry = wp.load_feedback_queue()[0]
        self.assertEqual(entry["_attempts"], 1)
        self.assertEqual(entry["_next_try_at"],
                         1000.0 + wp.FEEDBACK_BACKOFF_BASE)
        # Backed off: an immediate retry does not hammer the endpoint.
        self.assertEqual(wp.send_pending_feedback(
            cfg, opener=failing, now_epoch=1001.0), 0)
        self.assertEqual(len(calls), 1)
        # After backoff it retries and succeeds; queue clears.
        self.assertEqual(wp.send_pending_feedback(
            cfg, opener=lambda r, timeout=None: FakeResponse(200),
            now_epoch=1000.0 + wp.FEEDBACK_BACKOFF_BASE + 1), 1)
        self.assertEqual(wp.pending_feedback_count(), 0)

    def test_http_error_status_is_failure_and_stops_run(self):
        self.set_current("aaa")
        wp.like_current()
        wp.record_feedback("dislike")
        calls = []

        def opener(request, timeout=None):
            calls.append(1)
            return FakeResponse(500)
        self.assertEqual(wp.send_pending_feedback(
            self.configured(), opener=opener, now_epoch=0.0), 0)
        self.assertEqual(len(calls), 1)  # stops at first failure
        self.assertEqual(wp.pending_feedback_count(), 2)

    def test_max_per_run_caps_attempts(self):
        self.set_current("aaa")
        for _ in range(3):
            wp.like_current()
        sent = wp.send_pending_feedback(
            self.configured(),
            opener=lambda r, timeout=None: FakeResponse(200),
            max_per_run=2)
        self.assertEqual(sent, 2)
        self.assertEqual(wp.pending_feedback_count(), 1)

    def test_async_sender_thread_and_placeholder_noop(self):
        self.set_current("aaa")
        wp.like_current()
        # Placeholder: no thread, stays queued.
        cfg = dict(self.cfg, feedback_url="FEEDBACK_URL_TO_BE_SET")
        self.assertIsNone(wp.send_feedback_async(cfg))
        self.assertEqual(wp.pending_feedback_count(), 1)
        # Configured but unreachable localhost port: thread runs, the
        # failure is swallowed and the entry stays queued with backoff.
        cfg = dict(self.cfg,
                   feedback_url="http://127.0.0.1:9/feedback")
        thread = wp.send_feedback_async(cfg)
        self.assertIsNotNone(thread)
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(wp.pending_feedback_count(), 1)
        self.assertEqual(wp.load_feedback_queue()[0]["_attempts"], 1)


class FeedbackServer:
    """Local HTTP endpoint recording POSTs, like the real one will."""

    def __init__(self, status=201):
        self.posts = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                outer.posts.append({
                    "path": self.path,
                    "headers": dict(self.headers.items()),
                    "body": json.loads(body.decode()),
                })
                self.send_response(status)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       daemon=True)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/feedback"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class EndToEndTests(TempDataMixin, unittest.TestCase):
    def test_local_http_server_receives_post_end_to_end(self):
        self.set_current("pin7", category="cars")
        wp.like_current()
        with FeedbackServer() as server:
            cfg = dict(self.cfg, feedback_url=server.url,
                       feedback_key="insert-only")
            self.assertEqual(wp.send_pending_feedback(cfg), 1)
        self.assertEqual(len(server.posts), 1)
        post = server.posts[0]
        self.assertEqual(post["path"], "/feedback")
        self.assertEqual(post["headers"].get("X-Feedback-Key"),
                         "insert-only")
        self.assertEqual(list(post["body"].keys()),
                         list(wp.FEEDBACK_PAYLOAD_KEYS))
        self.assertEqual(post["body"]["id"], "pin7")
        self.assertEqual(post["body"]["verdict"], "like")
        self.assertEqual(wp.pending_feedback_count(), 0)

    def test_refill_sends_feedback_and_never_applies(self):
        self.set_current("aaa")
        wp.like_current()
        posts = []

        def opener(request, timeout=None):
            posts.append(json.loads(request.data.decode()))
            return FakeResponse(200)
        cfg = dict(self.cfg, feedback_url="https://feedback.example/h",
                   queue_size=1)
        # Queue already full (bbb waiting): refill adds nothing, sends
        # feedback, and must NOT change the current wallpaper.
        wp.write_json_atomic(wp.QUEUE_MANIFEST, [self.queue_item("bbb")])
        added = wp.refill(cfg, rng=random.Random(1),
                          fetcher=lambda c: [],
                          feedback_opener=opener)
        self.assertEqual(added, 0)
        self.assertEqual(len(posts), 1)
        self.assertEqual(wp.pending_feedback_count(), 0)
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "aaa")
        self.assertEqual([i["key"] for i in wp.load_queue()], ["bbb"])

    def test_logon_apply_sends_pending_feedback(self):
        self.set_current("aaa")
        wp.like_current()
        with FeedbackServer() as server:
            wp.CONFIG_PATH.write_text(json.dumps({
                "feedback_url": server.url,
                "min_change_interval_hours": 6}))
            # Within the interval: wallpaper kept, feedback still sent.
            self.assertEqual(wp.main(["--apply"]), 0)
        self.assertEqual(len(server.posts), 1)
        self.assertEqual(wp.pending_feedback_count(), 0)
        self.assertEqual(wp.read_json(wp.CURRENT_PATH, {})["id"], "aaa")

    def test_status_shows_pending_feedback_and_interval(self):
        self.set_current("aaa")
        wp.like_current()
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(wp.main(["--status"]), 0)
        text = out.getvalue()
        self.assertIn("Pending feedback to send: 1", text)
        self.assertIn("1 liked, 0 disliked (0 sent)", text)
        self.assertIn("Minimum change interval: 6 hours", text)
        self.assertIn("Last wallpaper change:", text)
        self.assertIn("Next change eligible:", text)

    def test_like_cli_queues_with_placeholder(self):
        self.set_current("aaa")
        wp.CONFIG_PATH.write_text(json.dumps(
            {"feedback_url": "FEEDBACK_URL_TO_BE_SET"}))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(wp.main(["--like"]), 0)
        self.assertIn("Liked!", out.getvalue())
        self.assertEqual(wp.pending_feedback_count(), 1)
        self.assertFalse(wp.is_paused())


if __name__ == "__main__":
    unittest.main()
