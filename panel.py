"""HTTP endpoints for the native AstrBot Dashboard plugin page."""

from astrbot.api import logger
from astrbot.api.web import error_response, json_response, request


PLUGIN_NAME = "astrbot_plugin_biliupfans"
PRIVATE_HEADERS = {"Cache-Control": "no-store"}


class Panel:
    def __init__(self, service):
        self._service = service

    def close(self) -> None:
        self._service = None

    def _route(self, method, handler):
        async def dispatch():
            if not request.username:
                return self._error("请先登录 AstrBot 后台。", 401)
            try:
                arguments = ()
                if method == "POST":
                    content_type = (request.content_type or "").split(";", 1)[0]
                    if content_type.strip().lower() != "application/json":
                        return self._error("请提交 JSON 请求。", 415)
                    payload = await request.json()
                    if not isinstance(payload, dict):
                        return self._error("请求体必须是 JSON 对象。", 400)
                    arguments = (payload,)

                service = self._service
                if service is None:
                    return self._error("粉丝监测插件当前不可用。", 503)
                data = await handler(service, *arguments)
                return json_response(data, headers=PRIVATE_HEADERS)
            except ValueError as error:
                return self._error(str(error), 400)
            except LookupError as error:
                return self._error(str(error), 404)
            except RuntimeError as error:
                return self._error(str(error), 503)
            except Exception:
                logger.exception("粉丝监测面板请求失败")
                return self._error("面板请求失败，请查看 AstrBot 日志。", 500)

        return dispatch

    @staticmethod
    def _error(message: str, status_code: int):
        return error_response(message, status_code=status_code, headers=PRIVATE_HEADERS)

    @staticmethod
    async def status(service):
        return service.status()

    @staticmethod
    async def history(service):
        uid = request.query.get("uid", "")
        try:
            hours = int(request.query.get("hours", "168"))
        except ValueError:
            raise ValueError("时间范围必须是整数小时。") from None
        return service.history(uid, hours)

    @staticmethod
    async def export_history(service):
        query = request.query
        try:
            hours = int(query.get("hours", "168"))
            until = query.get("until")
            until = None if until is None else int(until)
            at, sample_id = query.get("after_at"), query.get("after_id")
            after = None if at is None and sample_id is None else (int(at), int(sample_id))
        except (ValueError, TypeError):
            raise ValueError("导出参数必须是整数。") from None
        return service.export_history(query.get("uid", ""), hours, until, after)

    @staticmethod
    async def import_history(service, payload):
        return service.import_history(payload.get("uid"), payload.get("csv"))

    @staticmethod
    async def save(service, payload):
        return service.save_subscription(payload)

    @staticmethod
    async def remove(service, payload):
        service.remove_subscription(payload.get("id"))
        return {}

    @staticmethod
    async def poll(service, payload):
        return await service.manual_poll(payload.get("uid"))

    @staticmethod
    async def test(service, payload):
        await service.test_push(payload.get("id"))
        return {}


def register_panel(context, service) -> Panel:
    panel = Panel(service)
    routes = (
        ("status", "GET", panel.status, "查看监测状态与订阅"),
        ("history", "GET", panel.history, "查询粉丝数趋势"),
        ("export-history", "GET", panel.export_history, "导出粉丝数采样"),
        ("import-history", "POST", panel.import_history, "导入粉丝数采样"),
        ("save", "POST", panel.save, "保存订阅"),
        ("remove", "POST", panel.remove, "删除订阅"),
        ("poll", "POST", panel.poll, "立即采样"),
        ("test", "POST", panel.test, "测试订阅推送"),
    )
    for path, method, handler, description in routes:
        context.register_web_api(
            f"/{PLUGIN_NAME}/{path}", panel._route(method, handler), [method], description
        )
    return panel
