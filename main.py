"""AstrBot entry point for UP 主粉丝监测."""

import json
from pathlib import Path

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools, register
from astrbot.core.star.filter.command import GreedyStr
from astrbot.core.utils.astrbot_path import get_astrbot_config_path

from .bilibili import BilibiliClient
from .monitor import MINUTES_MAX, Monitor, valid_uid
from .panel import PLUGIN_NAME, register_panel
from .qq import QQSender, identify_conversation
from .storage import Store

OLD_CONFIG = "astrbot_plugin_upfanswatcher_config.json"


@register(PLUGIN_NAME, "UP Fans Dashboard", "追踪 B 站粉丝数并推送至 QQ 官方机器人", "1.2.0")
class UpFansDashboard(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.service = None
        self.panel = None

    def _setting(self, key, default, low, high, *, allow_zero=False):
        value = self.config.get(key, default)
        if type(value) is int and (low <= value <= high or (allow_zero and value == 0)):
            return value
        valid_range = f"{low}–{high}"
        if allow_zero:
            valid_range = f"0 或 {valid_range}"
        logger.warning("粉丝监测配置 %s 须为 %s，使用默认值 %s", key, valid_range, default)
        return default

    async def initialize(self):
        data_dir = StarTools.get_data_dir(PLUGIN_NAME)
        store = Store(data_dir / "fans.sqlite3")
        bili = qq = None
        try:
            bili = BilibiliClient()
            qq = QQSender(self.context)
            self.service = Monitor(
                store,
                bili,
                qq,
                logger,
                default_interval=self._setting("default_interval_minutes", 60, 1, MINUTES_MAX),
                history_days=self._setting("history_days", 90, 30, 365, allow_zero=True),
            )
            self.panel = register_panel(self.context, self.service)
            self.service.start()
        except BaseException:
            if self.service is not None:
                await self.terminate()
            else:
                if qq is not None:
                    await qq.close()
                if bili is not None:
                    await bili.close()
                store.close()
            raise

    async def terminate(self):
        if self.panel is not None:
            self.panel.close()
            self.panel = None
        if self.service is not None:
            service, self.service = self.service, None
            await service.close()

    def _monitor(self):
        if self.service is None:
            raise RuntimeError("粉丝监测插件尚未就绪")
        return self.service

    def _bind(self, event, label=""):
        service = self._monitor()
        umo, scene, openid = identify_conversation(event)
        appid, _ = service.qq.credentials(umo)
        kind = "QQ 群" if scene == "group" else "QQ 私聊"
        if len(label) > 40 or any(ord(char) < 32 for char in label):
            raise ValueError("会话备注须为 40 字以内的一行文字")
        previous = service.store.destination(umo)
        display = label.strip() or (
            previous["label"] if previous and previous["appid"] == appid
            else f"{kind} · {event.get_platform_id()} · {openid[-6:]}"
        )
        service.store.remember(umo, display, scene, openid, appid)
        service.poll_wake.set()
        service.send_wake.set()
        return umo, display

    @filter.command_group("fanwatch")
    def fanwatch(self):
        """QQ 官方机器人粉丝监测。"""

    @fanwatch.command("help")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def help_command(self, event: AstrMessageEvent):
        yield event.plain_result(
            "粉丝监测\n"
            "/fanwatch here [会话备注]　登记当前 QQ 会话\n"
            "/fanwatch add <UID> [分钟] [true/false]　添加订阅\n"
            "/fanwatch list　查看当前会话订阅\n"
            "/fanwatch test <UID>　向本会话测试主动推送\n"
            "/fanwatch remove <UID>　移除订阅\n"
            "/fanwatch migrate　导入旧插件中属于本会话的订阅"
        )

    @fanwatch.command("here")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def here_command(self, event: AstrMessageEvent, label: GreedyStr):
        """Bind the actual QQ conversation for WebUI selection."""
        try:
            _, display = self._bind(event, label)
            reply = f"已登记 {display}。请在 AstrBot WebUI 的「插件详情 → 粉丝监测」选择此会话。"
        except (ValueError, RuntimeError) as exc:
            reply = str(exc)
        yield event.plain_result(reply)

    @fanwatch.command("add")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def add_command(
        self, event: AstrMessageEvent, uid: str, minutes: int = -1, unchanged: str = "false"
    ):
        service = self._monitor()
        try:
            uid = valid_uid(uid)
            if unchanged.lower() not in {"true", "false"}:
                raise ValueError("最后一项须为 true 或 false")
            destination, _ = self._bind(event)
            subscription = service.save_subscription({
                "uid": uid,
                "destination": destination,
                "interval_minutes": service.default_interval if minutes == -1 else minutes,
                "notify_unchanged": unchanged.lower() == "true",
            })
            reply = (
                f"已订阅 UID {uid}，每 {subscription['interval_minutes']} 分钟采样。"
                "首次成功采样后建立对比基线。"
            )
        except (ValueError, RuntimeError) as exc:
            reply = str(exc)
        yield event.plain_result(reply)

    def _current_subscription(self, event, uid):
        destination, _, _ = identify_conversation(event)
        uid = valid_uid(uid)
        for sub in self._monitor().store.subscriptions():
            if sub["destination"] == destination and sub["uid"] == uid:
                return sub
        raise LookupError("当前会话没有这条订阅")

    @fanwatch.command("list")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def list_command(self, event: AstrMessageEvent):
        try:
            destination, _, _ = identify_conversation(event)
            rows = [
                sub for sub in self._monitor().store.subscriptions()
                if sub["destination"] == destination
            ]
            lines = ["当前会话订阅"]
            for sub in rows[:20]:
                count = sub["latest_count"]
                state = "监测中" if sub["enabled"] else "已暂停"
                title = f"{sub['label']} " if sub["label"] else ""
                stat = f"{count:,} 人" if count is not None else "等待采样"
                mode = {"realtime": "实时推送", "silent": "仅采样",
                        "digest": f"每日 {sub['digest_time']} 摘要"}[sub["push_mode"]]
                lines.append(f"{title}UID {sub['uid']} · {state} · {stat} · {mode}")
            if len(rows) > 20:
                lines.append(f"共 {len(rows)} 条，完整列表请打开粉丝监测页面。")
            reply = "\n".join(lines) if rows else "当前 QQ 会话暂无订阅"
        except (ValueError, RuntimeError) as exc:
            reply = str(exc)
        yield event.plain_result(reply)

    @fanwatch.command("remove")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def remove_command(self, event: AstrMessageEvent, uid: str):
        try:
            match = self._current_subscription(event, uid)
            self._monitor().remove_subscription(match["id"])
            reply = f"已移除 UID {match['uid']} 的订阅。"
        except (ValueError, LookupError, RuntimeError) as exc:
            reply = str(exc)
        yield event.plain_result(reply)

    @fanwatch.command("test")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def test_command(self, event: AstrMessageEvent, uid: str):
        try:
            match = self._current_subscription(event, uid)
            await self._monitor().test_push(match["id"])
            reply = "QQ 官方接口已接受测试消息，请在本会话确认收到。"
        except (ValueError, LookupError, RuntimeError) as exc:
            reply = str(exc)
        yield event.plain_result(reply)

    @fanwatch.command("migrate")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def migrate_command(self, event: AstrMessageEvent):
        try:
            reply = self._import_current_conversation(event)
        except (ValueError, RuntimeError, OSError) as exc:
            reply = f"导入失败：{exc}"
        yield event.plain_result(reply)

    def _import_current_conversation(self, event):
        service = self._monitor()
        destination, _ = self._bind(event)
        old_path = Path(get_astrbot_config_path()) / OLD_CONFIG
        if not old_path.is_file():
            return "未找到旧插件的标准配置文件，请在粉丝监测页面手动添加订阅。"
        old_config = json.loads(old_path.read_text(encoding="utf-8-sig"))
        entries = old_config.get("uplist") if isinstance(old_config, dict) else None
        if isinstance(entries, str):
            entries = json.loads(entries) if entries.strip() else []
        if not isinstance(entries, list):
            raise ValueError("旧配置中的 uplist 不是有效的订阅列表")
        legacy = f"{event.get_platform_name()}:{destination.split(':', 1)[1]}"
        imported = skipped = 0
        for item in entries:
            if not isinstance(item, dict) or item.get("umo") not in (destination, legacy):
                continue
            try:
                interval = item["time"]
                if isinstance(interval, str) and interval.isascii() and interval.isdecimal():
                    interval = int(interval)
                unchanged = str(item["ifequal"]).lower()
                if unchanged not in {"true", "false"}:
                    raise ValueError("无效的旧版推送开关")
                service.save_subscription({
                    "uid": str(item["uid"]),
                    "destination": destination,
                    "interval_minutes": interval,
                    "notify_unchanged": unchanged == "true",
                })
                imported += 1
            except (KeyError, ValueError):
                skipped += 1
        return f"当前 QQ 会话导入 {imported} 条，跳过重复或无效订阅 {skipped} 条。"
