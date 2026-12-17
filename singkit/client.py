"""唱歌服务的 HTTP 客户端。

唱歌服务（sing-service）跑在有显卡的机器上，负责搜歌、下载、分离人声、
RVC 换声、混音，最后回一个 mp3。这边只负责发请求、收文件。
"""

from __future__ import annotations

from typing import Any, Callable

DEFAULT_BASE = "http://172.17.0.1:9881"


def normalize_base(url: str | None) -> str:
    """把各种写法收敛成 http://host:port（去掉结尾斜杠和 /sing 之类的尾巴）。"""
    text = (url or "").strip()
    if not text:
        return DEFAULT_BASE
    text = text.rstrip("/")
    for tail in ("/sing", "/health", "/search"):
        if text.endswith(tail):
            text = text[: -len(tail)]
    return text.rstrip("/") or DEFAULT_BASE


class SingError(Exception):
    """唱歌服务返回的错误，文案已经是给用户看的。"""


def explain_status(status: int, detail: str) -> str:
    text = (detail or "").strip()
    lowered = text.lower()
    if status == 404:
        return "没搜到这首歌，换个歌名或者写清楚一点（比如「周杰伦 晴天」）"
    if status == 429:
        return "上一首还在录，等它唱完再点吧"
    if status in (502, 503, 504):
        if "地址" in text or "太小" in text:
            return "这首歌的音频拿不到，换一首试试"
        return f"唱歌服务那边不稳：{text[:120]}" if text else "唱歌服务暂时连不上"
    if "refused" in lowered or "cannot connect" in lowered or "connection" in lowered:
        return "连不上唱歌服务，确认那台机器的服务开着、隧道通着"
    if text:
        return text[:200]
    return f"唱歌服务返回 HTTP {status}"


class SingClient:
    def __init__(self, base: str | None = None, timeout: float = 900.0, log: Callable[[str], None] | None = None):
        self.base = normalize_base(base)
        self.timeout = max(30.0, float(timeout or 900.0))
        self._log = log or (lambda message: None)
        self._session = None

    # ---- 会话管理（延迟建，selfcheck 不需要 aiohttp） ----

    async def _sess(self):
        if self._session is None:
            import aiohttp

            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout, connect=30.0),
            )
        return self._session

    async def close(self) -> None:
        if self._session is not None:
            try:
                await self._session.close()
            finally:
                self._session = None

    async def describe(self) -> str:
        return self.base

    # ---- 接口 ----

    async def health(self) -> dict[str, Any]:
        import aiohttp

        session = await self._sess()
        try:
            async with session.get(f"{self.base}/health") as resp:
                data = await resp.json(content_type=None)
                return data if isinstance(data, dict) else {}
        except Exception as exc:
            raise SingError(f"连不上唱歌服务（{self.base}）：{exc}") from exc

    async def search(self, name: str, limit: int = 8) -> dict[str, Any]:
        import aiohttp

        session = await self._sess()
        params = {"name": name, "limit": str(limit)}
        try:
            async with session.get(f"{self.base}/search", params=params) as resp:
                if resp.status != 200:
                    detail = (await resp.text())[:300]
                    raise SingError(explain_status(resp.status, detail))
                data = await resp.json(content_type=None)
                return data if isinstance(data, dict) else {}
        except SingError:
            raise
        except Exception as exc:
            raise SingError(f"连不上唱歌服务（{self.base}）：{exc}") from exc

    async def sing(
        self,
        name: str,
        seconds: float = 40.0,
        ratio: float = 0.3,
        pitch: float = 0.0,
        voice: str = "",
        refresh: bool = False,
        start: float | None = None,
        chorus: bool = False,
        max_seconds: float | None = None,
        full: bool = False,
    ) -> tuple[bytes, str, dict[str, Any]]:
        """请求唱一首，回 (mp3 字节, 文件名, 片段信息)。

        start 是歌曲里的绝对起点（秒）；给了它就不看 ratio。
        chorus=True 时让服务端自动找副歌（高潮）那段，长度跟着副歌走，
        上限由 max_seconds 决定（默认用服务端配置）。
        full=True 时从歌头唱到歌尾（服务端限制最长 10 分钟）。
        片段信息里带实际起点 / 秒数 / 模式（固定片段、副歌或整首）。
        """
        import aiohttp

        session = await self._sess()
        params = {
            "name": name,
            "seconds": f"{float(seconds):g}",
            "ratio": f"{float(ratio):g}",
            "pitch": f"{float(pitch):g}",
        }
        if full:
            params["full"] = "true"
        else:
            if start is not None:
                params["start"] = f"{max(0.0, float(start)):g}"
            if chorus:
                params["chorus"] = "true"
                if max_seconds is not None:
                    params["max_seconds"] = f"{max(10.0, float(max_seconds)):g}"
        if voice:
            params["voice"] = voice
        if refresh:
            params["refresh"] = "true"
        try:
            async with session.post(f"{self.base}/sing", params=params) as resp:
                body = await resp.read()
                if resp.status != 200:
                    detail = ""
                    try:
                        detail = (resp.headers.get("Content-Type") or "").lower()
                        import json as _json

                        payload = _json.loads(body.decode("utf-8", "replace"))
                        detail = str(payload.get("detail") or payload.get("message") or "")
                    except Exception:
                        detail = body.decode("utf-8", "replace")[:300]
                    raise SingError(explain_status(resp.status, detail))
                if len(body) < 5000:
                    raise SingError("唱歌服务回来的文件太小了，估计是没生成成功")
                filename = f"{name}.mp3"
                disposition = resp.headers.get("Content-Disposition") or ""
                for marker in ("filename*=UTF-8''", "filename="):
                    if marker in disposition:
                        tail = disposition.split(marker, 1)[1].strip().strip('"')
                        if tail:
                            filename = tail
                            break
                info: dict[str, Any] = {}
                try:
                    if resp.headers.get("X-Clip-Start") is not None:
                        info["start"] = float(resp.headers["X-Clip-Start"])
                    if resp.headers.get("X-Clip-Seconds") is not None:
                        info["seconds"] = float(resp.headers["X-Clip-Seconds"])
                except Exception:
                    info = {}
                if resp.headers.get("X-Clip-Mode"):
                    info["mode"] = str(resp.headers["X-Clip-Mode"])
                return body, filename, info
        except SingError:
            raise
        except Exception as exc:
            raise SingError(f"点歌失败：{exc}") from exc
