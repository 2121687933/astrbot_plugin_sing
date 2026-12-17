"""冒烟测试：用一套假的 AstrBot 桩包把 main.py 真跑一遍。

    py -3 smoke_test.py

不连真服务、不装 AstrBot 也能验证命令注册、参数解析、发送逻辑。
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import sys
import tempfile
import types
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PLUGIN_DIR = Path(__file__).resolve().parent
PLUGIN_NAME = PLUGIN_DIR.name
sys.path.insert(0, str(PLUGIN_DIR.parent))

TMP = Path(tempfile.mkdtemp(prefix="sing-smoke-"))
DATA_ROOT = TMP / "data"
REGISTERED: list[tuple] = []
COMMANDS: list[tuple[str, set, object]] = []
CUSTOM_FILTERS: list[tuple[object, object]] = []


def _module(name: str, **attrs):
    mod = types.ModuleType(name)
    mod.__path__ = []  # 让子模块能挂上来
    for key, value in attrs.items():
        setattr(mod, key, value)
    sys.modules[name] = mod
    return mod


def _build_stubs() -> None:
    _module("astrbot")
    api = _module("astrbot.api")

    class _Logger:
        def info(self, *args, **kwargs):
            pass

        def warning(self, *args, **kwargs):
            pass

        def error(self, *args, **kwargs):
            pass

        def debug(self, *args, **kwargs):
            pass

    api.logger = _Logger()

    class _Filter:
        class CustomFilter:
            def filter(self, event, cfg):
                return False

        def command(self, name, alias=None, **kwargs):
            names = {name} | set(alias or [])

            def decorator(func):
                if not (inspect.isasyncgenfunction(func) or inspect.iscoroutinefunction(func)):
                    raise TypeError(f"命令 {name} 的 handler 必须是 async 函数")
                COMMANDS.append((name, names, func))
                return func

            return decorator

        def custom_filter(self, filter_cls):
            def decorator(func):
                if not (inspect.isasyncgenfunction(func) or inspect.iscoroutinefunction(func)):
                    raise TypeError(f"{filter_cls} 的 handler 必须是 async 函数")
                CUSTOM_FILTERS.append((filter_cls, func))
                return func

            return decorator

        def on_decorating_result(self, *args, **kwargs):
            def decorator(func):
                return func

            return decorator

        def on_llm_response(self, *args, **kwargs):
            def decorator(func):
                return func

            return decorator

    class AstrMessageEvent:
        def __init__(self, message: str = "", umo: str = "aiocqhttp:GroupMessage:100", sender: str = "1", group: str = "", admin: bool = False):
            self.message_str = message
            self.unified_msg_origin = umo
            self._sender = sender
            self._group = group
            self._admin = admin
            self.sent: list = []
            self.result = None
            self.platform_name = "aiocqhttp"
            self.llm_requested = True

        def get_sender_id(self):
            return self._sender

        def get_group_id(self):
            return self._group

        def is_admin(self):
            return self._admin

        def get_platform_name(self):
            return self.platform_name

        def should_call_llm(self, value: bool):
            self.llm_requested = bool(value)

        def plain_result(self, text: str):
            return ("plain", text)

        async def send(self, chain):
            self.sent.append(chain)

    class MessageChain:
        def __init__(self, chain=None):
            self.chain = list(chain or [])

    _module("astrbot.api.event", AstrMessageEvent=AstrMessageEvent, MessageChain=MessageChain, filter=_Filter())

    class Plain:
        def __init__(self, text: str = ""):
            self.text = text

    class Record:
        def __init__(self, file=None, url=None, **kwargs):
            self.file = file
            self.url = url

    class File:
        def __init__(self, name="", file="", url="", **kwargs):
            self.name = name
            self.file = file
            self.url = url

    _module("astrbot.api.message_components", Plain=Plain, Record=Record, File=File)

    class Star:
        def __init__(self, context=None):
            self.context = context

    class Context:
        def __init__(self):
            self.sent: list = []

        async def send_message(self, umo, chain):
            self.sent.append((umo, chain))

    def register(*args, **kwargs):
        def decorator(cls):
            REGISTERED.append(args)
            return cls

        return decorator

    class StarTools:
        @staticmethod
        def get_data_dir(name):
            return str(DATA_ROOT / name)

    _module("astrbot.api.star", Context=Context, Star=Star, register=register, StarTools=StarTools)

    utils = _module("astrbot.core.utils")
    _module("astrbot.core.utils.astrbot_path", get_astrbot_data_path=lambda: str(DATA_ROOT))
    _module("astrbot.core")
    _module("astrbot.core.message")


_build_stubs()
main_mod = importlib.import_module(f"{PLUGIN_NAME}.main")
SingPlugin = main_mod.SingPlugin

passed = 0
failed = 0


def check(name: str, fn) -> None:
    global passed, failed
    try:
        result = fn()
        if asyncio.iscoroutine(result):
            asyncio.run(result)
    except AssertionError as exc:
        failed += 1
        print(f"[X ] {name}: {exc}")
    except Exception as exc:  # noqa: BLE001
        failed += 1
        print(f"[X ] {name}: {type(exc).__name__}: {exc}")
    else:
        passed += 1
        print(f"[OK] {name}")


class FakeClient:
    base = "http://fake:9881"

    def __init__(self, *, fail: bool = False):
        self.calls: list[tuple] = []
        self.fail = fail
        self.closed = False

    async def search(self, name, limit=8):
        self.calls.append(("search", name))
        if self.fail:
            raise main_mod.SingError("连不上唱歌服务")
        return {"picked": {"name": "晴天", "artist": "周杰伦"}, "list": []}

    async def sing(self, name, **kwargs):
        self.calls.append(("sing", name, kwargs))
        if self.fail:
            raise main_mod.SingError("没唱成")
        if kwargs.get("full"):
            info = {"start": 0.0, "seconds": 215.0, "mode": "full"}
        elif kwargs.get("chorus"):
            info = {"start": 95.2, "seconds": 57.3, "mode": "chorus"}
        else:
            info = {
                "start": kwargs.get("start") if kwargs.get("start") is not None else 0.0,
                "seconds": float(kwargs.get("seconds") or 40.0),
                "mode": "fixed",
            }
        return b"a" * 9000, "晴天.mp3", info

    async def health(self):
        return {"ok": True, "service": "sing-service"}

    async def close(self):
        self.closed = True


def make_plugin(config=None, client=None):
    plugin = SingPlugin(None, config or {})
    if client is not None:
        plugin.client = client
    return plugin


def t_import() -> None:
    assert hasattr(main_mod, "SingPlugin")
    assert main_mod.PLUGIN_NAME == "astrbot_plugin_sing"


def t_register() -> None:
    assert REGISTERED, "没有调用 register"
    args = REGISTERED[0]
    assert args[0] == "astrbot_plugin_sing", args
    assert args[1] == "大肥鱼", args
    assert args[3] == "1.4.0", args


def t_commands() -> None:
    names = {name for name, _, _ in COMMANDS}
    assert names == {"点歌列表", "唱歌配置", "唱歌帮助"}, names
    assert CUSTOM_FILTERS, "唱歌意图过滤器没有注册"
    filter_cls, _ = CUSTOM_FILTERS[0]
    flt = filter_cls()
    assert flt.filter(main_mod.AstrMessageEvent("唱一首晴天"), {}) is True
    assert flt.filter(main_mod.AstrMessageEvent("唱整首晴天"), {}) is True
    assert flt.filter(main_mod.AstrMessageEvent("/唱一首 晴天 0:30-1:10"), {}) is True
    assert flt.filter(main_mod.AstrMessageEvent("/点歌 晴天"), {}) is True
    assert flt.filter(main_mod.AstrMessageEvent("今天天气不错"), {}) is False
    merged: set[str] = set()
    for _, alias_set, _ in COMMANDS:
        merged |= alias_set
    for expected in ("点歌列表", "singlist", "唱歌配置", "singinfo", "唱歌帮助", "singhelp"):
        assert expected in merged, f"少注册了 {expected}"


def t_args() -> None:
    plugin = make_plugin()
    assert plugin._args("/点歌 晴天") == "晴天"
    assert plugin._args("/点歌  周杰伦  晴天") == "周杰伦  晴天"
    assert plugin._args("/点歌") == ""
    assert plugin._args("") == ""


def t_data_dir() -> None:
    plugin = make_plugin()
    assert str(plugin.data_dir).endswith("astrbot_plugin_sing"), plugin.data_dir
    assert plugin.store.audio_dir.exists()


def t_guard_non_admin() -> None:
    plugin = make_plugin()
    event = main_mod.AstrMessageEvent("/点歌 晴天", admin=False)
    assert plugin._guard(event) != ""


def t_guard_admin() -> None:
    plugin = make_plugin()
    event = main_mod.AstrMessageEvent("/点歌 晴天", admin=True)
    assert plugin._guard(event) == ""


def t_guard_disabled() -> None:
    plugin = make_plugin({"enabled": False})
    event = main_mod.AstrMessageEvent("/点歌 晴天", admin=True)
    assert "关掉" in plugin._guard(event)


def t_rate_limit() -> None:
    plugin = make_plugin({"rate_limit_per_min": 2})
    event = main_mod.AstrMessageEvent("/点歌 晴天", admin=True)
    assert plugin._rate_ok("u1")
    assert plugin._rate_ok("u1")
    assert not plugin._rate_ok("u1")


async def t_sing_no_name() -> None:
    plugin = make_plugin(client=FakeClient())
    event = main_mod.AstrMessageEvent("点歌", admin=True)
    results = [r async for r in plugin._impl_sing(event)]
    assert results and "唱一首" in results[0][1], results


async def t_sing_segment() -> None:
    client = FakeClient()
    plugin = make_plugin(client=client)
    event = main_mod.AstrMessageEvent("唱一首 晴天 0:30-1:10", admin=True)
    results = [r async for r in plugin._impl_sing(event)]
    text = results[0][1]
    assert "0:30" in text and "40 秒" in text, text
    assert ("search", "晴天") in client.calls, client.calls
    await asyncio.sleep(0.05)
    sing_calls = [c for c in client.calls if c[0] == "sing"]
    assert sing_calls and sing_calls[-1][2].get("start") == 30.0, sing_calls
    assert sing_calls[-1][2].get("seconds") == 40.0, sing_calls


async def t_sing_no_space() -> None:
    client = FakeClient()
    plugin = make_plugin(client=client)
    event = main_mod.AstrMessageEvent("唱一首晴天", admin=True)
    results = [r async for r in plugin._impl_sing(event)]
    text = results[0][1]
    assert "晴天" in text and "练一下" in text, text
    assert ("search", "晴天") in client.calls, client.calls


async def t_sing_ok() -> None:
    client = FakeClient()
    plugin = make_plugin(client=client)
    event = main_mod.AstrMessageEvent("/点歌 晴天", admin=True)
    results = [r async for r in plugin._impl_sing(event)]
    assert results, "没有回复"
    text = results[0][1]
    assert "晴天" in text and "练一下" in text, text
    assert ("search", "晴天") in client.calls
    await asyncio.sleep(0.05)
    for task in list(main_mod.asyncio.all_tasks()):
        if task is asyncio.current_task():
            continue
    # 等后台任务把语音发出去
    for _ in range(50):
        if any(getattr(chain, "chain", None) for chain in event.sent):
            break
        await asyncio.sleep(0.02)
    assert event.sent, "后台任务没有发送任何东西"
    last = event.sent[-1]
    kinds = [type(comp).__name__ for comp in last.chain]
    assert "Record" in kinds, kinds
    record = next(comp for comp in last.chain if type(comp).__name__ == "Record")
    assert Path(record.file).exists(), record.file


async def t_sing_auto_chorus() -> None:
    client = FakeClient()
    plugin = make_plugin(client=client)
    event = main_mod.AstrMessageEvent("唱一首 晴天", admin=True)
    results = [r async for r in plugin._impl_sing(event)]
    text = results[0][1]
    assert "副歌" in text and "120 秒" in text, text
    await asyncio.sleep(0.05)
    sing_calls = [c for c in client.calls if c[0] == "sing"]
    assert sing_calls, client.calls
    kwargs = sing_calls[-1][2]
    assert kwargs.get("chorus") is True, kwargs
    assert kwargs.get("max_seconds") == 120.0, kwargs
    for _ in range(50):
        if event.sent:
            break
        await asyncio.sleep(0.02)
    caption = "".join(getattr(c, "text", "") for c in event.sent[-1].chain)
    assert "副歌" in caption and "57 秒" in caption and "1:35" in caption, caption


async def t_sing_chorus_keyword() -> None:
    client = FakeClient()
    plugin = make_plugin(client=client)
    event = main_mod.AstrMessageEvent("唱一首 晴天 副歌", admin=True)
    results = [r async for r in plugin._impl_sing(event)]
    assert "副歌" in results[0][1], results
    await asyncio.sleep(0.05)
    sing_calls = [c for c in client.calls if c[0] == "sing"]
    assert sing_calls and sing_calls[-1][2].get("chorus") is True, sing_calls


async def t_sing_auto_chorus_off() -> None:
    client = FakeClient()
    plugin = make_plugin({"auto_chorus": False}, client=client)
    event = main_mod.AstrMessageEvent("唱一首 晴天", admin=True)
    results = [r async for r in plugin._impl_sing(event)]
    text = results[0][1]
    assert "40 秒" in text and "副歌" not in text, text
    await asyncio.sleep(0.05)
    sing_calls = [c for c in client.calls if c[0] == "sing"]
    assert sing_calls and not sing_calls[-1][2].get("chorus"), sing_calls


async def t_sing_full_keyword() -> None:
    client = FakeClient()
    plugin = make_plugin(client=client)
    event = main_mod.AstrMessageEvent("唱一首 晴天 整首", admin=True)
    results = [r async for r in plugin._impl_sing(event)]
    text = results[0][1]
    assert "整首" in text, text
    await asyncio.sleep(0.05)
    sing_calls = [c for c in client.calls if c[0] == "sing"]
    assert sing_calls and sing_calls[-1][2].get("full") is True, sing_calls
    assert not sing_calls[-1][2].get("chorus"), sing_calls
    for _ in range(50):
        if event.sent:
            break
        await asyncio.sleep(0.02)
    caption = "".join(getattr(c, "text", "") for c in event.sent[-1].chain)
    assert "整首" in caption and "3:35" in caption, caption


async def t_sing_full_no_space() -> None:
    client = FakeClient()
    plugin = make_plugin(client=client)
    event = main_mod.AstrMessageEvent("唱整首晴天", admin=True)
    results = [r async for r in plugin._impl_sing(event)]
    text = results[0][1]
    assert "晴天" in text and "整首" in text, text
    await asyncio.sleep(0.05)
    sing_calls = [c for c in client.calls if c[0] == "sing"]
    assert sing_calls and sing_calls[-1][2].get("full") is True, sing_calls
    assert sing_calls[-1][1] == "晴天", sing_calls


async def t_sing_full_disabled() -> None:
    client = FakeClient()
    plugin = make_plugin({"allow_full_song": False}, client=client)
    event = main_mod.AstrMessageEvent("唱一首 晴天 整首", admin=True)
    results = [r async for r in plugin._impl_sing(event)]
    assert results and "关掉" in results[0][1], results
    assert not [c for c in client.calls if c[0] == "sing"], client.calls


async def t_sing_search_fail() -> None:
    plugin = make_plugin(client=FakeClient(fail=True))
    event = main_mod.AstrMessageEvent("/点歌 晴天", admin=True)
    results = [r async for r in plugin._impl_sing(event)]
    assert results and "连不上" in results[0][1], results


async def t_job_fail() -> None:
    plugin = make_plugin(client=FakeClient(fail=True))
    event = main_mod.AstrMessageEvent("/点歌 晴天", admin=True)
    await plugin._sing_job(event, event.unified_msg_origin, "晴天", "晴天", "周杰伦")
    assert event.sent, "失败时应该发一条文字说明"
    text = "".join(getattr(comp, "text", "") for comp in event.sent[-1].chain)
    assert "没唱成" in text, text


async def t_list_empty() -> None:
    plugin = make_plugin()
    plugin.store.records = []
    event = main_mod.AstrMessageEvent("/点歌列表", admin=True)
    results = [r async for r in plugin._impl_list(event)]
    assert results and "还没唱过" in results[0][1], results


async def t_list_rows() -> None:
    plugin = make_plugin()
    plugin.store.records = []
    path = plugin.store.audio_dir / "x.mp3"
    path.write_bytes(b"1")
    plugin.store.add("稻香", "周杰伦", path, 40.0, 1, umo="aiocqhttp:GroupMessage:100")
    event = main_mod.AstrMessageEvent("/点歌列表", admin=True)
    results = [r async for r in plugin._impl_list(event)]
    text = results[0][1]
    assert "稻香" in text and "周杰伦" in text, text


async def t_info() -> None:
    plugin = make_plugin(client=FakeClient())
    event = main_mod.AstrMessageEvent("/唱歌配置", admin=True)
    results = [r async for r in plugin._impl_info(event)]
    text = results[0][1]
    assert "唱歌服务" in text and "音色" in text and "正常" in text, text


async def t_help() -> None:
    plugin = make_plugin()
    event = main_mod.AstrMessageEvent("/唱歌帮助", admin=True)
    results = [r async for r in plugin.cmd_help(event)]
    text = results[0][1]
    assert "唱一首" in text and "点歌列表" in text and "0:30-1:10" in text and "整首" in text, text


def main() -> int:
    check("能导入 main 模块", t_import)
    check("register 参数正确", t_register)
    check("命令与唱歌意图过滤器都注册上了", t_commands)
    check("参数解析", t_args)
    check("数据目录落在 plugin_data 下", t_data_dir)
    check("非管理员被拦", t_guard_non_admin)
    check("管理员放行", t_guard_admin)
    check("关闭后拦下来", t_guard_disabled)
    check("限流生效", t_rate_limit)
    check("没写歌名给用法", t_sing_no_name)
    check("点歌走通并发出语音", t_sing_ok)
    check("唱一首晴天（无空格）能触发", t_sing_no_space)
    check("指定片段参数能解析并传给服务", t_sing_segment)
    check("默认自动按副歌长度唱", t_sing_auto_chorus)
    check("说副歌时按副歌模式", t_sing_chorus_keyword)
    check("关掉自动副歌后走固定片段", t_sing_auto_chorus_off)
    check("说整首时走整首模式", t_sing_full_keyword)
    check("唱整首晴天（无空格）能触发", t_sing_full_no_space)
    check("整首开关关掉时被拦", t_sing_full_disabled)
    check("搜不到时提示", t_sing_search_fail)
    check("生成失败时发文字", t_job_fail)
    check("列表为空时提示", t_list_empty)
    check("列表显示唱过的歌", t_list_rows)
    check("配置页显示服务状态", t_info)
    check("帮助文本", t_help)

    print(f"\n结果：{passed} 通过，{failed} 失败")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
