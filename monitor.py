"""Poll Bilibili once per due UID and deliver durable notifications per subscription."""

import asyncio
import csv
import io
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from time import monotonic, time

from .bilibili import BilibiliError, BilibiliRateLimit
from .qq import QQError

MINUTES_MAX = 10080
REQUEST_GAP = 2
DELIVERY_GAP = 4
COOLDOWN = 300
BEIJING_TIME = timezone(timedelta(hours=8))


def valid_uid(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,19}", value):
        raise ValueError("B 站 UID 必须为 1 至 19 位数字")
    number = int(value)
    if not 0 < number <= 2**63 - 1:
        raise ValueError("B 站 UID 超出有效范围")
    return str(number)


def bounded_int(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label}必须为 {low} 至 {high} 之间的整数")
    return value


def sub_id_value(value):
    return bounded_int(value, 1, 2**53 - 1, "订阅编号")


class Monitor:
    def __init__(self, store, bili, qq, logger, default_interval=60, history_days=90):
        self.store = store
        self.bili = bili
        self.qq = qq
        self.logger = logger
        self.default_interval = default_interval
        self.history_days = history_days
        self.poll_wake = asyncio.Event()
        self.send_wake = asyncio.Event()
        self.sample_lock = asyncio.Lock()
        self.send_lock = asyncio.Lock()
        self.tasks = []
        self.last_request = -REQUEST_GAP
        self.last_dispatch = -DELIVERY_GAP
        self.blocked_until = 0.0
        self.blocked_reason = None
        self.next_prune = 0
        self.closed = False

    def start(self):
        self.tasks = [
            asyncio.create_task(
                self._run(self.poll_wake, self._poll_step), name="upfans-sample"
            ),
            asyncio.create_task(
                self._run(self.send_wake, self._send_step), name="upfans-deliver"
            ),
        ]

    async def close(self):
        self.closed = True
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        async with self.sample_lock, self.send_lock:
            try:
                await self.bili.close()
            finally:
                try:
                    await self.qq.close()
                finally:
                    self.store.close()

    def status(self):
        return {
            "subscriptions": self.store.subscriptions(),
            "destinations": self.store.destinations(),
            "polling": self.sample_lock.locked(),
            "default_interval_minutes": self.default_interval,
            "sampling_error": self.blocked_reason if monotonic() < self.blocked_until else None,
        }

    def history(self, uid, hours):
        uid = valid_uid(uid)
        hours = bounded_int(hours, 0, 2160, "查询时长")
        since = None if hours == 0 else int(time()) - hours * 3600
        return {"uid": uid, "points": self.store.history(uid, since)}

    def export_history(self, uid, hours, until=None, after=None):
        uid = valid_uid(uid)
        hours = bounded_int(hours, 0, 2160, "查询时长")
        now = int(time())
        until = now if until is None else bounded_int(until, 0, now, "导出截止时间")
        if after is not None:
            bounded_int(after[0], 0, until, "采样时间")
            bounded_int(after[1], 1, 2**63 - 1, "采样编号")
        since = None if hours == 0 else until - hours * 3600
        return {"until": until, **self.store.export_samples(uid, since, until, after)}

    def import_history(self, uid, content):
        uid = valid_uid(uid)
        if not self.store.has_subscription(uid):
            raise LookupError("请先订阅此 UP 主再导入历史。")
        if not isinstance(content, str) or len(content.encode("utf-8")) > 1024 * 1024:
            raise ValueError("CSV 文件不能超过 1 MiB。")
        now = int(time())
        records = []
        reader = csv.reader(io.StringIO(content.lstrip("\ufeff"), newline=""), strict=True)
        try:
            header = [field.strip().lower() for field in next(reader, [])]
            date_cols = {"北京时间", "采样时间", "时间", "日期", "timestamp", "sampled_at", "time", "date", "datetime", "at"}
            count_cols = {"粉丝", "粉丝数", "粉丝数量", "fans", "followers", "fans_count", "follower_count", "count"}
            date_indices = [i for i, field in enumerate(header) if field in date_cols]
            count_indices = [i for i, field in enumerate(header) if field in count_cols]
            uid_indices = [i for i, field in enumerate(header) if field in {"uid", "b站uid"}]
            if len(date_indices) != 1 or len(count_indices) != 1 or len(uid_indices) > 1:
                raise ValueError("CSV 需要各有一列采样时间和粉丝数，例如「北京时间,粉丝数」。")
            for row in reader:
                if not row or not any(field.strip() for field in row):
                    continue
                if len(records) >= 50000:
                    raise ValueError("每次最多导入 50000 条采样。")
                try:
                    if len(row) != len(header):
                        raise ValueError()
                    if uid_indices and valid_uid(row[uid_indices[0]].strip()) != uid:
                        raise ValueError()
                    stamp = row[date_indices[0]].strip()
                    if re.fullmatch(r"[0-9]{10}|[0-9]{13}", stamp):
                        at = int(stamp) // (1000 if len(stamp) == 13 else 1)
                    else:
                        stamp = stamp.replace("/", "-")
                        dt = datetime.fromisoformat(stamp)
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=BEIJING_TIME)
                        at = int(dt.timestamp())
                    fans = row[count_indices[0]].strip()
                    if not re.fullmatch(r"[0-9]{1,19}", fans):
                        raise ValueError()
                    count = int(fans)
                    if not 0 <= at <= now or count > 2**53 - 1:
                        raise ValueError()
                except (ValueError, OverflowError, OSError):
                    raise ValueError(f"CSV 第 {reader.line_num} 行的时间、粉丝数或 UID 无效。") from None
                records.append((at, count))
        except csv.Error:
            raise ValueError(f"CSV 第 {reader.line_num} 行格式无效。") from None
        if not records:
            raise ValueError("CSV 未包含可导入的采样记录。")
        cutoff = now - self.history_days * 86400 if self.history_days else None
        return self.store.import_samples(uid, records, cutoff)

    def save_subscription(self, payload):
        sub_id = sub_id_value(payload["id"]) if "id" in payload else None
        uid = valid_uid(payload.get("uid"))
        label = payload.get("label", "")
        if not isinstance(label, str) or len(label) > 60 or any(ord(c) < 32 for c in label):
            raise ValueError("备注须为 60 个字符以内的一行文字")
        destination = payload.get("destination")
        if not isinstance(destination, str) or self.store.destination(destination) is None:
            raise ValueError("请在目标 QQ 会话发送 /fanwatch here，再选择已登记会话")
        interval = bounded_int(
            payload.get("interval_minutes", self.default_interval), 1, MINUTES_MAX, "采集间隔"
        )
        unchanged, enabled = payload.get("notify_unchanged", False), payload.get("enabled", True)
        if type(unchanged) is not bool or type(enabled) is not bool:
            raise ValueError("订阅开关必须为布尔值")
        old = self.store.subscription(sub_id) if sub_id is not None else None
        mode = payload.get("push_mode", old["push_mode"] if old else "realtime")
        if not isinstance(mode, str) or mode not in {"realtime", "digest", "silent"}:
            raise ValueError("推送方式无效")
        digest_time = payload.get("digest_time", old["digest_time"] if old else "21:00")
        if not isinstance(digest_time, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", digest_time):
            raise ValueError("摘要时间须为北京时间 HH:MM（00:00 至 23:59）")
        try:
            sub_id = self.store.save(
                sub_id, uid, label.strip(), destination, interval, unchanged, enabled, int(time()),
                mode, digest_time
            )
        except sqlite3.IntegrityError as exc:
            if exc.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
                raise
            raise ValueError("此 QQ 会话已经订阅该 UID") from exc
        self.poll_wake.set()
        self.send_wake.set()
        return next(row for row in self.store.subscriptions() if row["id"] == sub_id)

    def remove_subscription(self, sub_id):
        self.store.remove(sub_id_value(sub_id))
        self.poll_wake.set()
        self.send_wake.set()

    async def manual_poll(self, uid=None):
        if uid is None:
            uids = [row[0] for row in self.store.active_uids()]
        else:
            uid = valid_uid(uid)
            if not any(row["uid"] == uid for row in self.store.subscriptions()):
                raise LookupError("请先添加该 UID 的订阅")
            uids = [uid]
        errors = []
        checked = 0
        for uid in uids:
            async with self.sample_lock:
                if self.closed:
                    raise RuntimeError("插件正在重载，请稍后再试")
                error = await self._sample(uid, scheduled=False)
            if error:
                errors.append(f"UID {uid}：{error}")
            else:
                checked += 1
        return {"checked": checked, "failed": len(errors), "errors": errors}

    async def test_push(self, sub_id):
        sub_id = sub_id_value(sub_id)
        async with self.send_lock:
            await self._pace_delivery()
            sub = self.store.subscription(sub_id)
            label = sub["label"] or f"UID {sub['uid']}"
            message = f"【粉丝监测】{label} 的 QQ 主动推送测试。"
            await self.qq.send(self.store.destination(sub["destination"]), message)
            return {}

    async def _run(self, wake, step):
        while True:
            wake.clear()
            try:
                delay = await step()
            except Exception:
                self.logger.exception("粉丝监测后台任务出错")
                delay = 10
            if delay <= 0:
                continue
            try:
                await asyncio.wait_for(wake.wait(), delay)
            except TimeoutError:
                pass

    async def _sample(self, uid, scheduled):
        if monotonic() < self.blocked_until:
            return self.blocked_reason
        await asyncio.sleep(max(0, self.last_request + REQUEST_GAP - monotonic()))
        self.last_request = monotonic()
        try:
            count = await self.bili.followers(uid)
        except BilibiliError as exc:
            error = str(exc)
            if isinstance(exc, BilibiliRateLimit):
                self.blocked_until = monotonic() + COOLDOWN
                self.blocked_reason = error
            self.store.sample_failed(uid, int(time()), error, scheduled)
            self.logger.warning("粉丝监测 UID %s：%s", uid, error)
            return error
        self.store.record(uid, int(time()), count, scheduled)
        if scheduled:
            self.send_wake.set()
        return None

    async def _poll_step(self):
        now = int(time())
        if self.history_days > 0 and now >= self.next_prune:
            self.store.prune(now - self.history_days * 86400)
            self.next_prune = now + 86400
        remaining = self.blocked_until - monotonic()
        if remaining > 0:
            return remaining
        due = self.store.next_poll()
        if due is None:
            return 60
        if due["next_at"] > now:
            return min(60, due["next_at"] - now)
        async with self.sample_lock:
            due = self.store.next_poll()
            if due is not None and due["next_at"] <= int(time()):
                await self._sample(due["uid"], scheduled=True)
        return 0

    async def _pace_delivery(self):
        if self.closed:
            raise RuntimeError("插件正在重载，请稍后再试")
        await asyncio.sleep(max(0, self.last_dispatch + DELIVERY_GAP - monotonic()))
        if self.closed:
            raise RuntimeError("插件正在重载，请稍后再试")
        self.last_dispatch = monotonic()

    async def _send_step(self):
        async with self.send_lock:
            now = int(time())
            self.store.queue_digests(now)
            digest_at = self.store.next_digest()
            until_digest = 60 if digest_at is None else max(0, digest_at - now)
            job = self.store.next_delivery()
            if job is None:
                return min(60, until_digest)
            if job["next_attempt"] > now:
                return min(60, until_digest, job["next_attempt"] - now)
            await self._pace_delivery()
            # The user may have paused, deleted or moved the subscription while waiting.
            job = self.store.next_delivery()
            if job is None or job["next_attempt"] > int(time()):
                return 0
            label = job["label"] or f"UID {job['uid']}"
            delta = job["count"] - job["previous"]
            change = f"{delta:+,}" if delta else "无变化"
            sample_time = datetime.fromtimestamp(job["at"], BEIJING_TIME).strftime("%m-%d %H:%M")
            message = (
                f"【粉丝监测】{label}\n"
                f"当前 {job['count']:,} 人 · 变化 {change}\n"
                f"上次 {job['previous']:,} 人\n"
                f"采样时间 {sample_time}（北京时间）"
            )
            if job["kind"] == "digest":
                start = datetime.fromtimestamp(job["previous_at"], BEIJING_TIME).strftime("%m-%d %H:%M")
                rate = f"{delta / job['previous'] * 100:+.2f}%" if job["previous"] else "不适用（基线为 0）"
                message = (
                    f"【粉丝监测 · 每日摘要】{label}\n"
                    f"当前 {job['count']:,} 人 · 净变化 {change}\n"
                    f"较基线 {job['previous']:,} 人 · 增长率 {rate}\n"
                    f"采样区间 {start} 至 {sample_time}（北京时间）"
                )
                if job["previous_at"] == job["at"]:
                    message = (
                        f"【粉丝监测 · 每日摘要】{label}\n"
                        f"当前 {job['count']:,} 人\n"
                        f"首次采样，暂无增长对比\n"
                        f"采样时间 {sample_time}（北京时间）"
                    )
            error = None
            try:
                await self.qq.send(self.store.destination(job["destination"]), message)
            except QQError as exc:
                error = str(exc)
                self.logger.warning("粉丝监测订阅 %s：%s", job["subscription_id"], error)
            self.store.finish_delivery(job, int(time()), error)
            return 0
