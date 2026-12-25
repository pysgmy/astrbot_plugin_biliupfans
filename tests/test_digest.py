"""Offline regression tests for independent scheduled notifications."""
import asyncio
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
pkg = types.ModuleType("plugin_under_test")
pkg.__path__ = [str(ROOT)]
sys.modules[pkg.__name__] = pkg
# No external API calls, and no AstrBot installation is required.
try:
    import aiohttp  # noqa: F401
except ImportError:
    sys.modules["aiohttp"] = types.ModuleType("aiohttp")

from plugin_under_test.storage import Store, BEIJING_TIME, next_digest_time
from plugin_under_test.monitor import Monitor
from plugin_under_test.qq import QQError


def stamp(day, hour, minute=0):
    return int(datetime(2026, 12, day, hour, minute, tzinfo=BEIJING_TIME).timestamp())


class Sender:
    def __init__(self):
        self.messages = []
        self.fail = False

    async def send(self, target, message):
        if self.fail:
            raise QQError("temporary error")
        self.messages.append((target["umo"], message))


class DigestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "fans.sqlite3"
        self.store = Store(self.path)
        for dest in ("group1", "group2", "group3"):
            self.store.remember(dest, dest, "group", dest, "app")
        self.qq = Sender()
        self.diagnostic_sink = Mock(spec=["warning", "exception"])
        self.monitor = Monitor(self.store, None, self.qq, self.diagnostic_sink)
        self.start = stamp(25, 8)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def save(self, dest, mode="realtime", clock="21:00", **kwargs):
        payload = dict(uid="123", destination=dest, interval_minutes=5,
                       push_mode=mode, digest_time=clock, **kwargs)
        with patch("plugin_under_test.monitor.time", return_value=self.start):
            return self.monitor.save_subscription(payload)

    def jobs(self):
        return [dict(x) for x in self.store.db.execute("SELECT * FROM outbox ORDER BY id")]

    def test_modes_independent_and_persistent(self):
        r = self.save("group1")
        d = self.save("group2", "digest", "09:00")
        s = self.save("group3", "silent")
        self.assertEqual(d["digest_next_at"], stamp(25, 9))
        self.store.record("123", self.start, 100, True)
        self.store.record("123", stamp(25, 8, 5), 115, True)
        self.assertEqual([(j["subscription_id"], j["kind"]) for j in self.jobs()],
                         [(r["id"], "realtime")])
        self.store.queue_digests(stamp(25, 8, 59))
        self.assertEqual(len(self.jobs()), 1)
        self.store.queue_digests(stamp(25, 9))
        self.store.queue_digests(stamp(25, 9))
        self.assertEqual(len(self.jobs()), 2)
        job = self.jobs()[-1]
        self.assertEqual((job["subscription_id"], job["kind"], job["previous"], job["count"]),
                         (d["id"], "digest", 100, 115))
        self.assertEqual(job["previous_at"], self.start)
        self.store.close()
        self.store = Store(self.path)
        self.monitor.store = self.store
        self.assertEqual(self.store.subscription(d["id"])["digest_next_at"], stamp(26, 9))
        self.store.queue_digests(stamp(26, 9))
        self.assertEqual(len(self.jobs()), 2) # no new sample, no duplicate
        self.store.record("123", stamp(26, 9, 5), 115, True)
        self.store.queue_digests(stamp(27, 9))
        self.assertEqual(self.jobs()[-1]["previous"], 115)
        self.assertEqual(self.jobs()[-1]["count"], 115)
        self.assertEqual(len(self.store.history("123", None)), 3)
        self.assertFalse(any(j["subscription_id"] == s["id"] for j in self.jobs()))

    def test_mode_switch_and_pause_clear_queue(self):
        row = self.save("group1")
        self.store.record("123", self.start, 100, True)
        self.store.record("123", stamp(25, 8, 5), 120, True)
        self.assertEqual(len(self.jobs()), 1)
        row = self.save("group1", "digest", "09:00", id=row["id"])
        self.assertEqual(self.jobs(), [])
        self.store.record("123", stamp(25, 8, 10), 121, True)
        self.store.queue_digests(stamp(25, 9))
        self.assertEqual(len(self.jobs()), 1)
        row = self.save("group1", "digest", "10:00", id=row["id"])
        self.assertEqual(len(self.jobs()), 1)
        self.assertEqual(self.store.subscription(row["id"])["digest_baseline"], 121)
        self.assertEqual(row["digest_next_at"], stamp(25, 10))
        row = self.save("group1", "digest", "10:00", id=row["id"], enabled=False)
        self.assertIsNone(row["digest_next_at"])
        self.assertIsNone(row["next_at"])
        self.assertEqual(self.jobs(), [])
        row = self.save("group1", "digest", "10:00", id=row["id"])
        self.assertEqual(row["digest_next_at"], stamp(25, 10))

    def test_independent_times_and_downtime(self):
        a = self.save("group1", "digest", "09:00")
        b = self.save("group2", "digest", "20:30")
        self.store.record("123", self.start, 10, True)
        self.store.record("123", stamp(25, 8, 5), 20, True)
        self.store.queue_digests(stamp(25, 9))
        self.assertEqual([x["subscription_id"] for x in self.jobs()], [a["id"]])
        self.store.queue_digests(stamp(27, 21))
        self.assertEqual([x["subscription_id"] for x in self.jobs()], [a["id"], b["id"]])
        self.assertEqual(self.store.subscription(a["id"])["digest_next_at"], stamp(28, 9))
        self.assertEqual(self.store.subscription(b["id"])["digest_next_at"], stamp(28, 20, 30))

    def test_retry_and_message(self):
        row = self.save("group2", "digest", "09:00")
        self.store.record("123", self.start, 100, True)
        self.store.record("123", stamp(25, 8, 5), 110, True)
        now = stamp(25, 9)
        self.qq.fail = True
        with patch("plugin_under_test.monitor.time", return_value=now), patch("plugin_under_test.monitor.DELIVERY_GAP", 0):
            asyncio.run(self.monitor._send_step())
        self.assertEqual(self.jobs()[0]["attempts"], 1)
        self.diagnostic_sink.warning.assert_called_once()
        self.qq.fail = False
        with patch("plugin_under_test.monitor.time", return_value=now+61), patch("plugin_under_test.monitor.DELIVERY_GAP", 0):
            asyncio.run(self.monitor._send_step())
        self.assertEqual(self.jobs(), [])
        self.assertIn("每日摘要", self.qq.messages[0][1])
        self.assertIn("+10.00%", self.qq.messages[0][1])
        self.assertEqual(self.store.subscription(row["id"])["last_sent_at"], now+61)

    def test_single_first_sample_import_and_manual(self):
        self.save("group2", "digest", "09:00")
        self.store.import_samples("123", [(self.start-100, 1)])
        self.store.record("123", self.start, 100, False)
        self.store.queue_digests(stamp(25, 9))
        self.assertEqual(self.jobs(), [])
        self.store.record("123", stamp(25, 9, 5), 200, True)
        now = stamp(26, 9)
        with patch("plugin_under_test.monitor.time", return_value=now), patch("plugin_under_test.monitor.DELIVERY_GAP", 0):
            asyncio.run(self.monitor._send_step())
        self.assertIn("首次采样", self.qq.messages[0][1])
        self.assertNotIn("增长率", self.qq.messages[0][1])

    def test_validation(self):
        for bad in ("24:00", "9:00", "12:60", 900, None):
            with self.assertRaises(ValueError):
                self.save("group1", "digest", bad)
        for bad in ("weekly", [], None):
            with self.assertRaises(ValueError):
                self.save("group1", bad)
        self.assertEqual(next_digest_time(stamp(25, 0), "00:00"), stamp(26, 0))

    def test_old_database_migrates(self):
        self.store.close()
        old_path = Path(self.temp.name) / "old.sqlite3"
        from contextlib import closing
        with closing(sqlite3.connect(old_path)) as db, db:
            db.executescript("""
                CREATE TABLE destinations(umo TEXT PRIMARY KEY,label TEXT,scene TEXT,openid TEXT,appid TEXT);
                CREATE TABLE subscriptions(id INTEGER PRIMARY KEY AUTOINCREMENT,uid TEXT,label TEXT,
                    destination TEXT,interval_minutes INTEGER,notify_unchanged INTEGER,enabled INTEGER,
                    next_at INTEGER,baseline INTEGER,delivery_error TEXT,last_sent_at INTEGER,
                    UNIQUE(uid,destination));
                CREATE TABLE outbox(id INTEGER PRIMARY KEY AUTOINCREMENT,subscription_id INTEGER,
                    at INTEGER,previous INTEGER,count INTEGER,next_attempt INTEGER,attempts INTEGER DEFAULT 0);
                INSERT INTO destinations VALUES ('a','a','group','a','app');
                INSERT INTO subscriptions VALUES (7,'123','old','a',5,0,1,123,100,NULL,NULL);
                INSERT INTO outbox VALUES (1,7,100,90,100,100,0);
            """)
        self.store = Store(old_path)
        self.monitor.store = self.store
        self.assertEqual(self.store.subscription(7)["push_mode"], "realtime")
        self.assertEqual(self.store.subscription(7)["baseline"], 100)
        self.assertEqual(self.jobs()[0]["kind"], "realtime")
        self.store.record("123", 123, 110, True)
        self.assertEqual(len(self.jobs()), 2)
        self.assertEqual(self.store.subscription(7)["baseline"], 110)


if __name__ == "__main__":
    unittest.main()
