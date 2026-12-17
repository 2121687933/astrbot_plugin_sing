"""离线自检：不装 AstrBot、不连唱歌服务也能跑。

    py -3 selfcheck.py
"""

from __future__ import annotations

import io
import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from singkit.client import DEFAULT_BASE, SingError, SingClient, explain_status, normalize_base
from singkit.segment import is_intent, parse_request
from singkit.store import SingStore

passed = 0
failed = 0


def check(name: str, fn) -> None:
    global passed, failed
    try:
        fn()
    except AssertionError as exc:
        failed += 1
        print(f"[X ] {name}: {exc}")
    except Exception as exc:  # noqa: BLE001
        failed += 1
        print(f"[X ] {name}: {type(exc).__name__}: {exc}")
    else:
        passed += 1
        print(f"[OK] {name}")


def t_normalize_default() -> None:
    assert normalize_base("") == DEFAULT_BASE
    assert normalize_base(None) == DEFAULT_BASE
    assert normalize_base("   ") == DEFAULT_BASE


def t_normalize_slash() -> None:
    assert normalize_base("http://1.2.3.4:9881/") == "http://1.2.3.4:9881"
    assert normalize_base("http://1.2.3.4:9881") == "http://1.2.3.4:9881"


def t_normalize_tail() -> None:
    assert normalize_base("http://1.2.3.4:9881/sing") == "http://1.2.3.4:9881"
    assert normalize_base("http://1.2.3.4:9881/health") == "http://1.2.3.4:9881"
    assert normalize_base("http://1.2.3.4:9881/sing/") == "http://1.2.3.4:9881"


def t_client_base() -> None:
    client = SingClient("http://host:9881/sing", timeout=30)
    assert client.base == "http://host:9881"
    assert client.timeout == 30.0, client.timeout


def t_explain_404() -> None:
    text = explain_status(404, "没搜到")
    assert "没搜到" in text and "歌名" in text, text


def t_explain_429() -> None:
    assert "上一首" in explain_status(429, "")


def t_explain_502() -> None:
    text = explain_status(502, "拿不到播放地址")
    assert "换一首" in text, text


def t_explain_conn() -> None:
    text = explain_status(500, "Cannot connect to host 172.17.0.1:9881")
    assert "连不上" in text, text


def t_explain_fallback() -> None:
    assert explain_status(500, "自定义错误") == "自定义错误"
    assert "HTTP 500" in explain_status(500, "")


def t_store_basic() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = SingStore(tmp, keep=10)
        path = store.audio_dir / "a.mp3"
        path.write_bytes(b"x" * 100)
        record = store.add("晴天", "舟子", path, 40.0, 100, umo="umo-1")
        assert record.id == 1
        assert record.label == "晴天 · 舟子"
        assert len(store.recent()) == 1
        assert store.get(1) is not None
        assert store.get(999) is None


def t_store_persist() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = SingStore(tmp, keep=10)
        path = store.audio_dir / "b.mp3"
        path.write_bytes(b"y" * 50)
        store.add("稻香", "周杰伦", path, 30.0, 50, umo="umo-2")
        again = SingStore(tmp, keep=10)
        assert len(again.records) == 1
        assert again.records[0].name == "稻香"
        assert again.records[0].artist == "周杰伦"


def t_store_recent_filter() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = SingStore(tmp, keep=10)
        for index in range(3):
            path = store.audio_dir / f"c{index}.mp3"
            path.write_bytes(b"z")
            store.add(f"歌{index}", "", path, 10.0, 1, umo="umo-a" if index < 2 else "umo-b")
        rows = store.recent(10, umo="umo-a")
        assert len(rows) == 2, rows
        assert all(r.umo == "umo-a" for r in rows)


def t_store_trim() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = SingStore(tmp, keep=10)
        for index in range(14):
            path = store.audio_dir / f"d{index}.mp3"
            path.write_bytes(b"q")
            store.add(f"trim{index}", "", path, 10.0, 1)
        assert len(store.records) == 10, len(store.records)
        assert not (store.audio_dir / "d0.mp3").exists()


def t_store_total_size() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = SingStore(tmp, keep=10)
        path = store.audio_dir / "e.mp3"
        path.write_bytes(b"w" * 1234)
        store.add("大小", "", path, 10.0, 1234)
        assert store.total_size() == 1234, store.total_size()


def t_sing_error_is_exception() -> None:
    try:
        raise SingError("boom")
    except SingError as exc:
        assert str(exc) == "boom"


def t_parse_basic() -> None:
    parsed = parse_request("唱一首 晴天")
    assert parsed is not None
    name, opts = parsed
    assert name == "晴天", parsed
    assert opts["start"] is None and opts["seconds"] is None and opts["ratio"] is None, opts
    assert not opts.get("chorus"), opts


def t_parse_no_space() -> None:
    parsed = parse_request("唱一首晴天")
    assert parsed is not None and parsed[0] == "晴天", parsed
    parsed = parse_request("/唱一首 周杰伦 晴天")
    assert parsed is not None and parsed[0] == "周杰伦 晴天", parsed


def t_parse_range() -> None:
    parsed = parse_request("唱一首 晴天 0:30-1:10")
    assert parsed is not None
    name, opts = parsed
    assert name == "晴天", parsed
    assert opts["start"] == 30.0 and opts["seconds"] == 40.0, opts


def t_parse_start() -> None:
    parsed = parse_request("唱一首 晴天 1:20")
    assert parsed is not None
    name, opts = parsed
    assert name == "晴天" and opts["start"] == 80.0, parsed
    parsed = parse_request("唱一首 晴天 45秒")
    assert parsed is not None and parsed[1]["start"] == 45.0, parsed


def t_parse_keywords() -> None:
    parsed = parse_request("唱一首 晴天 副歌")
    assert parsed is not None and parsed[1].get("chorus") is True, parsed
    parsed = parse_request("唱一首 晴天 高潮")
    assert parsed is not None and parsed[1].get("chorus") is True, parsed
    parsed = parse_request("唱一首 晴天 开头")
    assert parsed is not None and parsed[1]["start"] == 0.0, parsed
    parsed = parse_request("唱一首 晴天 结尾")
    assert parsed is not None and parsed[1]["ratio"] == 0.95, parsed


def t_parse_full() -> None:
    for text in (
        "唱一首 晴天 整首",
        "唱整首晴天",
        "唱整首 晴天",
        "点歌 晴天 完整版",
        "唱一首 晴天 一整首",
        "唱一首 晴天 全曲",
        "唱一首 晴天 整首歌",
    ):
        parsed = parse_request(text)
        assert parsed is not None, text
        assert parsed[0] == "晴天", (text, parsed)
        assert parsed[1].get("full") is True, (text, parsed)
    parsed = parse_request("唱一首 晴天 0:30-1:10")
    assert parsed is not None and not parsed[1].get("full"), parsed


def t_is_intent() -> None:
    assert is_intent("唱一首晴天")
    assert is_intent("唱整首晴天")
    assert is_intent("点歌")
    assert is_intent("/点歌 晴天")
    assert not is_intent("今天天气不错")
    assert not is_intent("")
    # 管理指令不能被当成歌名
    assert not is_intent("点歌列表")
    assert not is_intent("唱歌配置")
    assert not is_intent("唱歌帮助")
    assert parse_request("点歌列表") is None


def main() -> int:
    check("normalize_base 空值用默认地址", t_normalize_default)
    check("normalize_base 去掉尾斜杠", t_normalize_slash)
    check("normalize_base 去掉 /sing 尾巴", t_normalize_tail)
    check("SingClient 构造时规范化地址", t_client_base)
    check("explain_status 404 提示换歌名", t_explain_404)
    check("explain_status 429 提示排队", t_explain_429)
    check("explain_status 502 提示换一首", t_explain_502)
    check("explain_status 连接错误翻成人话", t_explain_conn)
    check("explain_status 其它错误原样透传", t_explain_fallback)
    check("SingStore 增查", t_store_basic)
    check("SingStore 落盘后能重新加载", t_store_persist)
    check("SingStore 按会话过滤", t_store_recent_filter)
    check("SingStore 超量裁剪并删文件", t_store_trim)
    check("SingStore 统计总大小", t_store_total_size)
    check("SingError 是异常", t_sing_error_is_exception)
    check("解析基础唱歌请求", t_parse_basic)
    check("解析无空格/斜杠写法", t_parse_no_space)
    check("解析时间区间片段", t_parse_range)
    check("解析起点时间", t_parse_start)
    check("解析副歌/开头/结尾", t_parse_keywords)
    check("解析整首模式", t_parse_full)
    check("唱歌意图判定", t_is_intent)

    print(f"\n结果：{passed} 通过，{failed} 失败")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
