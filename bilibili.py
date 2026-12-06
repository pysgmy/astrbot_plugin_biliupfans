"""Read public follower counts from Bilibili."""

import json

import aiohttp

RELATION_URL = "https://api.bilibili.com/x/relation/stat"
USER_AGENT = (
    "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


class BilibiliError(RuntimeError):
    """The request did not produce a verified count."""


class BilibiliRateLimit(BilibiliError):
    """Bilibili requires a pause before the next request."""


class BilibiliClient:
    def __init__(self):
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=12),
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )

    async def close(self):
        await self.session.close()

    async def followers(self, uid: str) -> int:
        try:
            async with self.session.get(
                RELATION_URL,
                params={"vmid": uid},
                headers={"Referer": f"https://space.bilibili.com/{uid}/"},
                allow_redirects=False,
            ) as response:
                if response.status in {412, 429}:
                    raise BilibiliRateLimit(f"B 站触发风控或限流（HTTP {response.status}）")
                if response.status != 200:
                    raise BilibiliError(f"B 站接口返回 HTTP {response.status}")
                payload = await response.json(content_type=None)
        except TimeoutError as exc:
            raise BilibiliError("B 站接口请求超时") from exc
        except aiohttp.ClientError as exc:
            raise BilibiliError("连接 B 站接口失败，请检查服务端网络") from exc
        except (json.JSONDecodeError, UnicodeError) as exc:
            raise BilibiliError("B 站接口返回了无法解析的数据") from exc

        if not isinstance(payload, dict):
            raise BilibiliError("B 站接口响应格式异常")
        code = payload.get("code")
        if type(code) is not int:
            raise BilibiliError("B 站接口缺少有效状态码")
        if code in {-352, -412, -509}:
            raise BilibiliRateLimit(f"B 站触发风控或限流（{code}）")
        if code != 0:
            raise BilibiliError(f"B 站接口拒绝查询（{code}），请检查 UID")
        data = payload.get("data")
        count = data.get("follower") if isinstance(data, dict) else None
        if not isinstance(data, dict) or str(data.get("mid")) != uid:
            raise BilibiliError("B 站接口返回的 UID 与请求不一致")
        if type(count) is not int or not 0 <= count <= (2**53 - 1):
            raise BilibiliError("B 站接口未返回有效的粉丝数")
        return count
