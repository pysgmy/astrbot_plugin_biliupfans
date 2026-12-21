"""SQLite storage and the transaction that turns samples into notifications."""

import sqlite3
from pathlib import Path


class Store:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS destinations (
                umo TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                scene TEXT NOT NULL CHECK(scene IN ('group', 'c2c')),
                openid TEXT NOT NULL,
                appid TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uid TEXT NOT NULL,
                label TEXT NOT NULL,
                destination TEXT NOT NULL REFERENCES destinations(umo),
                interval_minutes INTEGER NOT NULL,
                notify_unchanged INTEGER NOT NULL,
                enabled INTEGER NOT NULL,
                next_at INTEGER,
                baseline INTEGER,
                delivery_error TEXT,
                last_sent_at INTEGER,
                UNIQUE(uid, destination)
            );
            CREATE INDEX IF NOT EXISTS due_subscriptions ON subscriptions(next_at);
            CREATE TABLE IF NOT EXISTS samples (
                id INTEGER PRIMARY KEY,
                uid TEXT NOT NULL,
                at INTEGER NOT NULL,
                count INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS samples_uid_at ON samples(uid, at, id);
            CREATE INDEX IF NOT EXISTS samples_at ON samples(at);
            CREATE TABLE IF NOT EXISTS sampling_state (
                uid TEXT PRIMARY KEY,
                error TEXT,
                failures INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subscription_id INTEGER NOT NULL
                    REFERENCES subscriptions(id) ON DELETE CASCADE,
                at INTEGER NOT NULL,
                previous INTEGER NOT NULL,
                count INTEGER NOT NULL,
                next_attempt INTEGER NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS outbox_subscription ON outbox(subscription_id, id);
        """)

    def close(self):
        self.db.close()

    def remember(self, umo, label, scene, openid, appid):
        with self.db:
            previous = self.destination(umo)
            self.db.execute("""
                INSERT INTO destinations VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(umo) DO UPDATE SET label=excluded.label,
                    scene=excluded.scene, openid=excluded.openid, appid=excluded.appid
            """, (umo, label, scene, openid, appid))
            if previous is not None and previous["appid"] != appid:
                self.db.execute("""
                    DELETE FROM outbox WHERE subscription_id IN (
                        SELECT id FROM subscriptions WHERE destination=?
                    )
                """, (umo,))
                self.db.execute("""
                    UPDATE subscriptions SET enabled=0, next_at=NULL, baseline=NULL,
                        delivery_error=NULL, last_sent_at=NULL WHERE destination=?
                """, (umo,))

    def destination(self, umo):
        return self.db.execute(
            "SELECT * FROM destinations WHERE umo=?", (umo,)
        ).fetchone()

    def destinations(self):
        return [
            dict(row) for row in self.db.execute(
                """SELECT umo, label FROM destinations ORDER BY label, umo"""
            )
        ]

    def subscriptions(self):
        rows = self.db.execute("""
            SELECT s.id, s.uid, s.label, s.destination, s.interval_minutes,
                s.notify_unchanged, s.enabled, s.next_at, s.last_sent_at,
                sample.count AS latest_count, sample.at AS latest_at,
                sampling_state.error AS sampling_error, s.delivery_error,
                (SELECT COUNT(*) FROM outbox WHERE subscription_id=s.id) AS pending
            FROM subscriptions s
            LEFT JOIN sampling_state ON sampling_state.uid=s.uid
            LEFT JOIN samples sample ON sample.id=(
                SELECT id FROM samples WHERE uid=s.uid ORDER BY at DESC, id DESC LIMIT 1
            )
            ORDER BY s.id
        """)
        result = []
        for row in rows:
            item = dict(row)
            item["enabled"] = bool(item["enabled"])
            item["notify_unchanged"] = bool(item["notify_unchanged"])
            errors = (item.pop("sampling_error"), item.pop("delivery_error"))
            item["last_error"] = "；".join(error for error in errors if error) or None
            result.append(item)
        return result

    def subscription(self, sub_id):
        row = self.db.execute(
            "SELECT * FROM subscriptions WHERE id=?", (sub_id,)
        ).fetchone()
        if row is None:
            raise LookupError("该订阅已不存在")
        return row

    def save(self, sub_id, uid, label, destination, interval, unchanged, enabled, now):
        next_at = now if enabled else None
        with self.db:
            if sub_id is None:
                cursor = self.db.execute("""
                    INSERT INTO subscriptions (
                        uid, label, destination, interval_minutes,
                        notify_unchanged, enabled, next_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (uid, label, destination, interval, unchanged, enabled, next_at))
                return cursor.lastrowid

            old = self.subscription(sub_id)
            reset = (old["uid"], old["destination"]) != (uid, destination)
            restart = reset or bool(old["enabled"]) != enabled
            reschedule = restart or old["interval_minutes"] != interval
            if not reschedule:
                next_at = old["next_at"]
            self.db.execute("""
                UPDATE subscriptions SET uid=?, label=?, destination=?, interval_minutes=?,
                    notify_unchanged=?, enabled=?, next_at=?, baseline=?,
                    delivery_error=?, last_sent_at=? WHERE id=?
            """, (
                uid, label, destination, interval, unchanged, enabled, next_at,
                None if restart else old["baseline"],
                None if restart else old["delivery_error"],
                None if reset else old["last_sent_at"],
                sub_id,
            ))
            if restart:
                self.db.execute("DELETE FROM outbox WHERE subscription_id=?", (sub_id,))
            elif old["notify_unchanged"] and not unchanged:
                self.db.execute("""
                    DELETE FROM outbox WHERE subscription_id=? AND previous=count
                """, (sub_id,))
            return sub_id

    def remove(self, sub_id):
        with self.db:
            cursor = self.db.execute("DELETE FROM subscriptions WHERE id=?", (sub_id,))
            if cursor.rowcount == 0:
                raise LookupError("该订阅已不存在")

    def next_poll(self):
        return self.db.execute("""
            SELECT uid, next_at FROM subscriptions WHERE next_at IS NOT NULL
            ORDER BY next_at, id LIMIT 1
        """).fetchone()

    def active_uids(self):
        return self.db.execute("SELECT DISTINCT uid FROM subscriptions WHERE enabled=1")

    def record(self, uid, at, count, scheduled):
        with self.db:
            self.db.execute("INSERT INTO samples (uid, at, count) VALUES (?, ?, ?)", (
                uid, at, count,
            ))
            self.db.execute("DELETE FROM sampling_state WHERE uid=?", (uid,))
            if not scheduled:
                return

            due = self.db.execute("""
                SELECT id, baseline, interval_minutes, notify_unchanged
                FROM subscriptions WHERE uid=? AND enabled=1 AND next_at<=?
                ORDER BY id
            """, (uid, at)).fetchall()
            for sub in due:
                previous = sub["baseline"]
                if previous is not None and (previous != count or sub["notify_unchanged"]):
                    self.db.execute("""
                        INSERT INTO outbox (subscription_id, at, previous, count, next_attempt)
                        VALUES (?, ?, ?, ?, ?)
                    """, (sub["id"], at, previous, count, at))
                self.db.execute("""
                    UPDATE subscriptions SET baseline=?, next_at=? WHERE id=?
                """, (count, at + sub["interval_minutes"] * 60, sub["id"]))

    def sample_failed(self, uid, at, error, scheduled):
        with self.db:
            self.db.execute("""
                INSERT INTO sampling_state (uid, error, failures) VALUES (?, ?, 1)
                ON CONFLICT(uid) DO UPDATE SET error=excluded.error, failures=failures+1
            """, (uid, error))
            if scheduled:
                failures = self.db.execute(
                    "SELECT failures FROM sampling_state WHERE uid=?", (uid,)
                ).fetchone()[0]
                delay = min(60 * 2 ** min(failures - 1, 5), 1800)
                self.db.execute("""
                    UPDATE subscriptions SET next_at=?
                    WHERE uid=? AND enabled=1 AND next_at<=?
                """, (at + delay, uid, at))

    def history(self, uid, since):
        if since is None:
            rows = self.db.execute(
                "SELECT at, count FROM samples WHERE uid=? ORDER BY at, id", (uid,)
            ).fetchall()
        else:
            rows = self.db.execute(
                "SELECT at, count FROM samples WHERE uid=? AND at>=? ORDER BY at, id",
                (uid, since),
            ).fetchall()
        # Keep both time boundaries when limiting the number of chart points.
        if len(rows) > 1800:
            last = len(rows) - 1
            rows = [rows[index * last // 1799] for index in range(1800)]
        return [dict(row) for row in rows]

    def export_samples(self, uid, since, until, after):
        clauses, params = ["uid=?", "at<=?"], [uid, until]
        if since is not None:
            clauses.append("at>=?")
            params.append(since)
        if after is not None:
            clauses.append("(at, id) > (?, ?)")
            params.extend(after)
        rows = self.db.execute(
            "SELECT id, at, count FROM samples WHERE "
            + " AND ".join(clauses) + " ORDER BY at, id LIMIT 5001",
            params,
        ).fetchall()
        next_cursor = [rows[4999]["at"], str(rows[4999]["id"])] if len(rows) > 5000 else None
        return {
            "points": [[row["at"], row["count"]] for row in rows[:5000]],
            "next_cursor": next_cursor,
        }

    def has_subscription(self, uid):
        return self.db.execute(
            "SELECT 1 FROM subscriptions WHERE uid=? LIMIT 1", (uid,)
        ).fetchone() is not None

    def import_samples(self, uid, records, cutoff=None):
        imported = expired = 0
        with self.db:
            for at, count in records:
                result = self.db.execute("""
                    INSERT INTO samples(uid, at, count)
                    SELECT ?, ?, ?
                    WHERE NOT EXISTS (SELECT 1 FROM samples WHERE uid=? AND at=?)
                """, (uid, at, count, uid, at))
                imported += result.rowcount
                if cutoff is not None and at < cutoff:
                    expired += result.rowcount
        return {"imported": imported, "skipped": len(records) - imported, "outside_retention": expired}

    def next_delivery(self):
        return self.db.execute("""
            SELECT o.*, s.uid, s.label, s.destination
            FROM subscriptions s JOIN outbox o
                ON o.id=(SELECT MIN(id) FROM outbox WHERE subscription_id=s.id)
            WHERE s.enabled=1
            ORDER BY o.next_attempt, o.id LIMIT 1
        """).fetchone()

    def finish_delivery(self, job, now, error):
        with self.db:
            if error is None:
                changed = self.db.execute("DELETE FROM outbox WHERE id=?", (job["id"],))
                if changed.rowcount:
                    self.db.execute("""
                        UPDATE subscriptions SET delivery_error=NULL, last_sent_at=?
                        WHERE id=?
                    """, (now, job["subscription_id"]))
                return
            # Permission failures are retried slowly while still visible in WebUI.
            delay = min(60 * 2 ** min(job["attempts"], 6), 3600)
            changed = self.db.execute("""
                UPDATE outbox SET attempts=attempts+1, next_attempt=? WHERE id=?
            """, (now + delay, job["id"]))
            if changed.rowcount:
                self.db.execute("""
                    UPDATE subscriptions SET delivery_error=? WHERE id=?
                """, (error, job["subscription_id"]))

    def prune(self, cutoff):
        with self.db:
            self.db.execute("DELETE FROM samples WHERE at<?", (cutoff,))
