"""QQ Open Platform transport for proactive text notifications."""

import re
from time import monotonic

import aiohttp

QQ_API = "https://api.bot.qq.com"
ADAPTERS = {"qq_official", "qq_official_webhook"}
OPENID_FORMAT = re.compile(r"[A-Za-z0-9_-]{1,128}")
QQ_ERROR_DETAILS = {
    "40034100": "已触发 QQ 主动消息额度限制",
    "40034101": "请确认机器人仍在目标 QQ 群",
    "40034105": "请检查此会话的机器人主动发言权限",
    "40054003": "请确认机器人仍在目标 QQ 群",
    "40054004": "目标用户尚未与此机器人建立 QQ 私聊",
    "40054013": "目标会话拒收机器人主动消息",
}


class QQError(RuntimeError):
    pass


def identify_conversation(event):
    if event.get_platform_name() not in ADAPTERS:
        raise ValueError("请从 QQ 官方机器人的普通群聊或 QQ 私聊执行此指令")
    # Both ordinary QQ groups and channels are GroupMessage in AstrBot.
    raw = event.message_obj.raw_message
    group = getattr(raw, "group_openid", None)
    user = getattr(getattr(raw, "author", None), "user_openid", None)
    if group:
        scene, openid, message_type = "group", group, "GroupMessage"
    elif user:
        scene, openid, message_type = "c2c", user, "FriendMessage"
    else:
        raise ValueError("当前消息没有 QQ 群或私聊 OpenID，请在普通 QQ 群或私聊操作")

    platform_id = event.get_platform_id()
    # Conversation isolation can replace event.session_id with the sender's ID.
    # The incoming group OpenID still identifies the actual delivery target.
    if (
        not isinstance(platform_id, str)
        or not platform_id
        or ":" in platform_id
        or event.message_obj.type.value != message_type
        or not isinstance(openid, str)
        or not OPENID_FORMAT.fullmatch(openid)
    ):
        raise ValueError("无法确认当前 QQ 会话地址，请检查平台适配器配置")
    return f"{platform_id}:{message_type}:{openid}", scene, openid


class QQSender:
    def __init__(self, context):
        self.context = context
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12))
        self.tokens: dict[str, tuple[str, float]] = {}

    async def close(self):
        self.tokens.clear()
        await self.session.close()

    def credentials(self, umo):
        platform = self.context.get_platform_inst(umo.split(":", 1)[0])
        if platform is None or platform.meta().name not in ADAPTERS:
            raise QQError("找不到目标会话对应的 QQ 官方机器人实例")
        appid, secret = getattr(platform, "appid", None), getattr(platform, "secret", None)
        if not appid or not secret:
            raise QQError("目标 QQ 官方机器人缺少 AppID 或 AppSecret")
        return str(appid), str(secret)

    async def _post(self, path, payload, headers=None):
        try:
            async with self.session.post(
                f"{QQ_API}{path}", json=payload, headers=headers, allow_redirects=False,
            ) as response:
                try:
                    data = await response.json(content_type=None)
                except (ValueError, UnicodeError):
                    data = {}
                return response.status, data if isinstance(data, dict) else {}
        except TimeoutError as exc:
            raise QQError("QQ 官方接口请求超时，发送结果未知") from exc
        except aiohttp.ClientError as exc:
            raise QQError("连接 QQ 官方接口失败，请检查服务端网络") from exc

    @staticmethod
    def _message(status, data, action):
        code = data.get("err_code") or data.get("code")
        if type(code) is int or isinstance(code, str) and re.fullmatch(r"-?[0-9]{1,12}", code):
            if str(code) != "0":
                return f"QQ {action}失败（HTTP {status}，平台错误码 {code}）"
        return f"QQ {action}未确认成功（HTTP {status}）"

    async def _token(self, appid, secret):
        cached = self.tokens.get(appid)
        if cached and cached[1] > monotonic():
            return cached[0]
        status, data = await self._post(
            "/app/getAppAccessToken", {"appId": appid, "clientSecret": secret},
        )
        token = data.get("access_token")
        if status != 200 or not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,4096}", token):
            raise QQError(self._message(status, data, "获取访问令牌"))
        try:
            lifetime = int(data.get("expires_in", 0))
        except (ValueError, TypeError, OverflowError):
            lifetime = 0
        self.tokens[appid] = (token, monotonic() + max(0, lifetime - 60))
        return token

    async def send(self, destination, text):
        appid, secret = self.credentials(destination["umo"])
        if appid != destination["appid"]:
            raise QQError("机器人 AppID 已更换，请在目标 QQ 会话重新登记并选择新会话")
        scene, openid = destination["scene"], destination["openid"]
        if scene not in {"group", "c2c"} or not OPENID_FORMAT.fullmatch(openid):
            raise QQError("保存的 QQ 会话地址无效，请重新登记")
        resource = "groups" if scene == "group" else "users"
        path = f"/v2/{resource}/{openid}/messages"
        payload = {"msg_type": 0, "content": text}

        for attempt in range(2):
            token = await self._token(appid, secret)
            status, data = await self._post(path, payload, {"Authorization": f"QQBot {token}"})
            if status == 401 and attempt == 0:
                self.tokens.pop(appid, None)
                continue
            message_id = data.get("id")
            code = data.get("err_code") or data.get("code")
            if 200 <= status < 300 and code in (None, 0, "0") and (
                isinstance(message_id, str) and message_id.strip()
            ):
                return
            error = self._message(status, data, "主动发送")
            detail = QQ_ERROR_DETAILS.get(str(code))
            if detail is None and status == 403:
                detail = "请检查此会话的机器人主动发言权限"
            if detail is None and status == 429:
                detail = "已触发 QQ 发送频率限制"
            if detail:
                error += f"，{detail}"
            raise QQError(error)
