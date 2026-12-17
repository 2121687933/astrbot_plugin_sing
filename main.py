"""点歌唱歌：让机器人换成自己的音色，把一首歌的副歌唱出来发给你。

搜索、下载、人声分离、RVC 换声、混音都由配套的 sing-service 完成，
这个插件只负责收命令、催进度、把 mp3 发回聊天里。
"""

from __future__ import annotations

import asyncio
import importlib
import re
import time
from pathlib import Path
from typing import Any, AsyncGenerator

import astrbot.api.message_components as Comp
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

from .singkit import SingClient, SingError, SingStore
from .singkit.segment import DEFAULT_RATIO, DEFAULT_SECONDS, is_intent, parse_request

try:
    from astrbot.core.utils.astrbot_path import get_astrbot_data_path
except Exception:  # pragma: no cover - 老版本没有这个模块
    get_astrbot_data_path = None

try:
    from astrbot.api.star import StarTools
except Exception:  # pragma: no cover
    StarTools = None

PLUGIN_NAME = "astrbot_plugin_sing"
TTS_RVC_PLUGIN = "astrbot_plugin_tts_rvc"
DEFAULT_SERVICE = "http://172.17.0.1:9881"
DEFAULT_VOICE = "xilian"
DEFAULT_CHORUS_MAX = 120.0
MAX_NAME_LEN = 60

HELP_TEXT = (
    "想听我唱歌，直接说就行：\n"
    "唱一首晴天    或者    唱一首 周杰伦 晴天\n\n"
    "默认会自动找副歌（高潮）来唱，唱多长看副歌有多长（最长 2 分钟），\n"
    "不是固定 40 秒了。想自己指定片段就把时间写在歌名后面：\n"
    "唱一首 晴天 0:30-1:10   —— 从 30 秒唱到 1 分 10 秒\n"
    "唱一首 晴天 1:20        —— 从 1 分 20 秒开始唱一段\n"
    "唱一首 晴天 开头 / 副歌 / 结尾\n"
    "唱一首 晴天 整首        —— 从头唱到尾（也可以直接说 唱整首晴天，最长 10 分钟）\n\n"
    "我会先去网上找这首歌，截一段，换成自己的声音唱出来。\n"
    "第一次唱一首歌要等一两分钟，我会先说一句「我去练一下」，\n"
    "唱好了直接把语音发过来。同一首歌再点就快了。\n\n"
    "点歌列表 —— 我最近唱过的\n"
    "唱歌配置 —— 看看唱歌服务通不通\n"
    "唱歌帮助 —— 就是这段话"
)


def _data_dir() -> Path:
    try:
        if get_astrbot_data_path is not None:
            return Path(get_astrbot_data_path()) / "plugin_data" / PLUGIN_NAME
    except Exception:
        pass
    try:
        if StarTools is not None:
            return Path(StarTools.get_data_dir(PLUGIN_NAME))
    except Exception:
        pass
    return Path(__file__).resolve().parent / "data"


def _chain(components: list[Any]):
    for module_name in (
        "astrbot.api.event",
        "astrbot.core.message.message_event_result",
        "astrbot.core.message.message_chain",
    ):
        try:
            module = importlib.import_module(module_name)
            factory = getattr(module, "MessageChain", None)
            if factory is not None:
                return factory(chain=list(components))
        except Exception:
            continue
    raise RuntimeError("这个 AstrBot 版本里找不到 MessageChain")


def _record(path: Path):
    try:
        return Comp.Record(file=str(path), url=str(path))
    except TypeError:
        return Comp.Record(file=str(path))


class SingIntentFilter(filter.CustomFilter):
    """让「唱一首XXX」「/点歌 XXX」这类说法都能触发点歌。

    用自定义过滤器而不是 CommandFilter，是因为 CommandFilter 要求指令和参数之间
    必须有空格，「唱一首晴天」这种连着写的说法会匹配不到。
    """

    def filter(self, event, cfg) -> bool:  # noqa: A002
        return is_intent(getattr(event, "message_str", "") or "")


@register(
    PLUGIN_NAME,
    "大肥鱼",
    "点一首歌，让机器人换上自己的音色唱一段发给你",
    "1.4.0",
)
class SingPlugin(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = config or {}
        self.data_dir = _data_dir()
        self.store = SingStore(self.data_dir, keep=int(self._cfg("keep_records", 100)))
        self.client = SingClient(
            self._service_url(),
            timeout=float(self._cfg("timeout", 900.0)),
            log=logger.info,
        )
        self._job_lock = asyncio.Lock()
        self._hits: dict[str, list[float]] = {}

    # ------------------------------------------------------------------ 配置

    def _cfg(self, key: str, default: Any = None) -> Any:
        value = self.config.get(key, default)
        return default if value is None else value

    def _service_url(self) -> str:
        return str(self._cfg("service_url", "") or DEFAULT_SERVICE)

    def _voice(self) -> str:
        voice = str(self._cfg("voice", "") or "").strip()
        if voice:
            return voice
        detected = self._tts_rvc_voice()
        return detected or DEFAULT_VOICE

    def _tts_rvc_voice(self) -> str:
        """从 TTS-RVC 插件的配置里借一下音色，省得两边各配一遍。"""
        try:
            base = _data_dir().parent.parent
            cfg_path = base / "config" / f"{TTS_RVC_PLUGIN}_config.json"
            if not cfg_path.exists():
                return ""
            import json

            data = json.loads(cfg_path.read_text("utf-8-sig"))
            return str(data.get("voice_id") or "").strip()
        except Exception:
            return ""

    def _allowed(self, event: AstrMessageEvent) -> bool:
        if not bool(self._cfg("enabled", True)):
            return False
        users = [str(x) for x in (self._cfg("allowed_users", []) or [])]
        groups = [str(x) for x in (self._cfg("allowed_groups", []) or [])]
        try:
            sender = str(event.get_sender_id() or "")
        except Exception:
            sender = ""
        try:
            group = str(event.get_group_id() or "")
        except Exception:
            group = ""
        if users and sender in users:
            return True
        if groups and group in groups:
            return True
        if bool(self._cfg("admin_only", True)):
            try:
                return bool(event.is_admin())
            except Exception:
                return False
        return True

    def _rate_ok(self, key: str) -> bool:
        limit = int(self._cfg("rate_limit_per_min", 3) or 0)
        if limit <= 0:
            return True
        now = time.time()
        window = [t for t in self._hits.get(key, []) if now - t < 60.0]
        if len(window) >= limit:
            self._hits[key] = window
            return False
        window.append(now)
        self._hits[key] = window
        return True

    def _guard(self, event: AstrMessageEvent, *, limit: bool = True) -> str:
        if not bool(self._cfg("enabled", True)):
            return "点歌功能被关掉了"
        if not self._allowed(event):
            return "点歌只有管理员能用"
        if limit and not self._rate_ok(self._umo(event)):
            return "点太快啦，等我唱完这首再点"
        return ""

    # ------------------------------------------------------------------ 工具

    def _umo(self, event: AstrMessageEvent) -> str:
        try:
            return str(getattr(event, "unified_msg_origin", "") or "")
        except Exception:
            return ""

    def _args(self, message: str) -> str:
        """把「/点歌 晴天」里的「晴天」抠出来。"""
        text = (message or "").strip()
        if not text:
            return ""
        parts = text.split(None, 1)
        return parts[1].strip() if len(parts) > 1 else ""

    async def _send(self, umo: str, event: AstrMessageEvent | None, chain) -> None:
        errors: list[str] = []
        if event is not None:
            try:
                await event.send(chain)
                return
            except Exception as exc:  # noqa: BLE001
                errors.append(f"event.send: {exc}")
        try:
            await self.context.send_message(umo, chain)
            return
        except Exception as exc:  # noqa: BLE001
            errors.append(f"send_message: {exc}")
        raise RuntimeError(" / ".join(errors))

    async def _notify(self, umo: str, event: AstrMessageEvent | None, text: str) -> None:
        try:
            await self._send(umo, event, _chain([Comp.Plain(text)]))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[sing] 回消息失败：{exc}")

    # ------------------------------------------------------------------ 命令

    @filter.custom_filter(SingIntentFilter)
    async def cmd_sing(self, event: AstrMessageEvent):
        async for result in self._impl_sing(event):
            yield result

    @filter.command("点歌列表", alias={"singlist"})
    async def cmd_list(self, event: AstrMessageEvent):
        async for result in self._impl_list(event):
            yield result

    @filter.command("唱歌配置", alias={"singinfo"})
    async def cmd_info(self, event: AstrMessageEvent):
        async for result in self._impl_info(event):
            yield result

    @filter.command("唱歌帮助", alias={"singhelp"})
    async def cmd_help(self, event: AstrMessageEvent):
        yield event.plain_result(HELP_TEXT)

    # ------------------------------------------------------------------ 实现

    @staticmethod
    def _fmt_time(seconds: float) -> str:
        minutes, secs = divmod(max(0, int(seconds)), 60)
        return f"{minutes}:{secs:02d}"

    def _segment_label(self, start: float | None, seconds: float, ratio: float, chorus: bool = False, max_seconds: float = DEFAULT_CHORUS_MAX, full: bool = False) -> str:
        if full:
            return "唱整首歌（原曲多长就唱多长，最长 10 分钟，会慢一点）"
        if chorus:
            return f"自动找副歌（高潮）那段来唱，最长 {int(max_seconds)} 秒"
        if start is not None:
            return f"从 {self._fmt_time(start)} 开始，唱 {int(seconds)} 秒"
        if ratio <= 0:
            return f"从头唱 {int(seconds)} 秒"
        return f"唱 {int(seconds)} 秒（默认片段）"

    async def _impl_sing(self, event: AstrMessageEvent):
        try:
            event.should_call_llm(False)
        except Exception:
            pass
        blocked = self._guard(event)
        if blocked:
            yield event.plain_result(blocked)
            return

        parsed = parse_request(getattr(event, "message_str", "") or "")
        if parsed is None:
            yield event.plain_result("想听我唱歌就说：唱一首晴天")
            return
        name, opts = parsed
        if len(name) > MAX_NAME_LEN:
            yield event.plain_result("歌名太长了，写短一点")
            return

        start = opts.get("start")
        seconds_opt = opts.get("seconds")
        ratio_opt = opts.get("ratio")
        max_seconds = float(self._cfg("chorus_max_seconds", DEFAULT_CHORUS_MAX) or DEFAULT_CHORUS_MAX)
        # 说了「副歌/高潮」就按副歌；什么都没指定且开了自动副歌，也按副歌
        explicit_segment = start is not None or seconds_opt is not None or ratio_opt is not None
        full = bool(opts.get("full")) and not explicit_segment
        if full and not bool(self._cfg("allow_full_song", True)):
            yield event.plain_result("整首模式关掉了，想唱整首的话让主人把 allow_full_song 打开")
            return
        chorus = False if full else (
            bool(opts.get("chorus"))
            or (not explicit_segment and bool(self._cfg("auto_chorus", True)))
        )
        seconds = float(seconds_opt or self._cfg("clip_seconds", DEFAULT_SECONDS) or DEFAULT_SECONDS)
        ratio = ratio_opt
        if ratio is None:
            ratio = float(self._cfg("clip_ratio", DEFAULT_RATIO) or 0.0)

        try:
            found = await self.client.search(name, limit=5)
        except SingError as exc:
            yield event.plain_result(str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[sing] 搜索出错：{exc}")
            yield event.plain_result(f"搜索出错了：{exc}")
            return

        picked = (found or {}).get("picked") or {}
        if not picked:
            yield event.plain_result(f"没搜到《{name}》，换个歌名试试")
            return

        title = str(picked.get("name") or name)
        artist = str(picked.get("artist") or "")
        umo = self._umo(event)
        try:
            event.should_call_llm(False)
        except Exception:
            pass
        asyncio.create_task(
            self._sing_job(
                event, umo, name, title, artist,
                start=start, seconds=seconds, ratio=ratio,
                chorus=chorus, max_seconds=max_seconds, full=full,
            )
        )

        yield event.plain_result(
            f"找到《{title}》" + (f" —— {artist}" if artist else "") + "\n"
            f"{self._segment_label(start, seconds, ratio, chorus=chorus, max_seconds=max_seconds, full=full)}\n"
            "我去练一下，唱好了直接发过来（第一次要一两分钟）"
        )

    async def _sing_job(
        self,
        event: AstrMessageEvent,
        umo: str,
        name: str,
        title: str,
        artist: str,
        *,
        start: float | None = None,
        seconds: float | None = None,
        ratio: float | None = None,
        chorus: bool = False,
        max_seconds: float | None = None,
        full: bool = False,
    ) -> None:
        seconds = float(seconds if seconds is not None else (self._cfg("clip_seconds", DEFAULT_SECONDS) or DEFAULT_SECONDS))
        ratio = float(ratio if ratio is not None else (self._cfg("clip_ratio", DEFAULT_RATIO) or 0.0))
        pitch = float(self._cfg("pitch", 0.0) or 0.0)
        voice = self._voice()
        info: dict[str, Any] = {}
        try:
            async with self._job_lock:
                kwargs: dict[str, Any] = {
                    "seconds": seconds,
                    "ratio": ratio,
                    "pitch": pitch,
                    "voice": voice,
                }
                if full:
                    kwargs["full"] = True
                else:
                    if start is not None:
                        kwargs["start"] = start
                    if chorus:
                        kwargs["chorus"] = True
                        kwargs["max_seconds"] = float(max_seconds if max_seconds is not None else DEFAULT_CHORUS_MAX)
                result = await self.client.sing(name, **kwargs)
                if len(result) == 3:
                    audio, filename, info = result
                else:  # 老版客户端返回 (audio, filename)
                    audio, filename = result
                    info = {}
                effective_seconds = float(info.get("seconds") or seconds)
                clip_start = info.get("start")
                if clip_start is None:
                    clip_start = start
                mode = str(info.get("mode") or ("full" if full else ("chorus" if chorus else "fixed")))
                stamp = time.strftime("%Y%m%d-%H%M%S")
                safe = re.sub(r'[\\/:*?"<>|\s]+', "_", title)[:40] or "song"
                target = self.store.audio_dir / f"{stamp}-{safe}.mp3"
                target.write_bytes(audio)
                self.store.add(
                    name=title,
                    artist=artist,
                    path=target,
                    seconds=effective_seconds,
                    size=len(audio),
                    umo=umo,
                )
        except SingError as exc:
            await self._notify(umo, event, f"没唱成：{exc}")
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[sing] 生成失败：{exc}")
            await self._notify(umo, event, f"唱到一半出错了：{exc}")
            return

        caption = f"《{title}》" + (f" —— {artist}" if artist else "")
        if mode == "full":
            caption += f"（整首，共 {self._fmt_time(effective_seconds)}）"
        elif mode == "chorus" and clip_start is not None:
            caption += f"（副歌 {self._fmt_time(float(clip_start))} 起，唱了 {int(effective_seconds)} 秒）"
        elif clip_start is not None:
            caption += f"（{self._fmt_time(float(clip_start))} 起）"
        try:
            await self._send(umo, event, _chain([_record(target), Comp.Plain(caption)]))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[sing] 发送失败：{exc}")
            await self._notify(umo, event, f"唱好了但发不出去：{exc}")

    async def _impl_list(self, event: AstrMessageEvent):
        blocked = self._guard(event, limit=False)
        if blocked:
            yield event.plain_result(blocked)
            return
        records = self.store.recent(10, self._umo(event))
        if not records:
            yield event.plain_result("我还没唱过歌，说「唱一首晴天」试试")
            return
        lines = ["我最近唱过的："]
        for record in records:
            stamp = time.strftime("%m-%d %H:%M", time.localtime(record.time))
            lines.append(f"{stamp}  {record.label}")
        yield event.plain_result("\n".join(lines))

    async def _impl_info(self, event: AstrMessageEvent):
        blocked = self._guard(event, limit=False)
        if blocked:
            yield event.plain_result(blocked)
            return
        auto_chorus = bool(self._cfg("auto_chorus", True))
        if auto_chorus:
            segment_line = (
                f"默认片段：自动找副歌（高潮），最长 {int(self._cfg('chorus_max_seconds', DEFAULT_CHORUS_MAX) or DEFAULT_CHORUS_MAX)} 秒"
                f"（副歌多长就唱多长，不是固定 {int(self._cfg('clip_seconds', DEFAULT_SECONDS) or DEFAULT_SECONDS)} 秒）"
            )
        else:
            segment_line = f"默认片段：{self._cfg('clip_seconds', 40.0)} 秒（从 {self._cfg('clip_ratio', 0.3)} 的位置开始）"
        lines = [
            f"唱歌服务：{self.client.base}",
            f"音色：{self._voice()}",
            segment_line,
            "指定片段：唱一首 晴天 0:30-1:10 / 1:20 / 开头 / 副歌 / 结尾",
            "唱整首：唱一首 晴天 整首（也可以 唱整首晴天，最长 10 分钟）",
            f"变调：{self._cfg('pitch', 0)} 半音",
            f"唱过的歌：{len(self.store.records)} 首",
        ]
        try:
            health = await self.client.health()
            if health.get("ok"):
                lines.append("服务状态：正常")
            else:
                lines.append(f"服务状态：不太对（{health}）")
        except SingError as exc:
            lines.append(f"服务状态：{exc}")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"服务状态：{exc}")
        yield event.plain_result("\n".join(lines))

    async def terminate(self):
        await self.client.close()
