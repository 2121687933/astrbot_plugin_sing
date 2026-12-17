"""解析「唱一首XXX」里的歌名和片段参数。

纯函数、不依赖 AstrBot，方便离线自检。

支持的写法：
    唱一首 晴天
    唱一首晴天
    唱一首 晴天 0:30-1:10     从 30 秒唱到 70 秒
    唱一首 晴天 1:20          从 1 分 20 秒开始唱一段
    唱一首 晴天 45秒          从 45 秒开始唱一段
    唱一首 晴天 副歌 / 高潮     自动找副歌段来唱（长度跟着副歌走）
    唱一首 晴天 开头           从头唱
    唱一首 晴天 结尾           唱最后一段
    唱一首 晴天 整首           唱完整首歌（也可以写「唱整首晴天」）
"""

from __future__ import annotations

import re

DEFAULT_SECONDS = 40.0
DEFAULT_RATIO = 0.3

_FULL_WORD = r"(?:一整首|整首(?:歌)?|完整版?|全曲|整曲|full)"
_FULL_PREFIX = re.compile(rf"^{_FULL_WORD}\s*[：:，,]?\s*(?P<rest>.+)$", re.I)
_FULL_ALIASES = {"一整首", "整首", "整首歌", "完整", "完整版", "全曲", "整曲", "full"}

# 指令前缀；「唱一首晴天」「唱整首晴天」没有空格也要认
_INTENT_PATTERNS = (
    re.compile(r"^(?:/)?\s*唱一首\s*[：:，,]?\s*(.+)$", re.I),
    re.compile(r"^(?:/)?\s*点歌\s*[：:，,]?\s*(.+)$", re.I),
    re.compile(r"^(?:/)?\s*唱歌\s*[：:，,]?\s*(.+)$", re.I),
    re.compile(rf"^(?:/)?\s*唱\s*(?={_FULL_WORD})(.+)$", re.I),
    re.compile(r"^(?:/)?\s*唱\s+(.+)$", re.I),
    re.compile(r"^(?:/)?\s*sing\s+(.+)$", re.I),
)

_TIME = r"(?:\d{1,2}:\d{2}|\d+(?:\.\d+)?\s*(?:秒|s))"
_RANGE_TAIL = re.compile(rf"\s*(?P<a>{_TIME})\s*[-~到至]\s*(?P<b>{_TIME})\s*$", re.I)
_SINGLE_TAIL = re.compile(rf"\s*(?P<a>{_TIME})\s*$", re.I)
_KEYWORD_TAIL = re.compile(
    rf"[\s,，]*(?P<kw>副歌|高潮|chorus|开头|前奏|从头|结尾|最后|{_FULL_WORD})[\s!！。.~]*$",
    re.I,
)

_MMSS = re.compile(r"^(\d{1,2}):(\d{2})$")
_NUM_UNIT = re.compile(r"^(\d+(?:\.\d+)?)\s*(?:秒|s)$", re.I)

# 副歌：交给服务端按音频能量找高潮段落，唱多长由副歌长度决定
_CHORUS_ALIASES = {"副歌", "高潮", "chorus"}
# 结尾：服务端会把起点夹到「总时长 - 片段长度」，ratio 取 0.95 就能唱到最后
_RATIO_ALIASES = {"结尾": 0.95, "最后": 0.95}
_ZERO_ALIASES = {"开头", "前奏", "从头"}


def _parse_time(token: str) -> float | None:
    text = (token or "").strip()
    m = _MMSS.match(text)
    if m:
        minutes, seconds = int(m.group(1)), int(m.group(2))
        if seconds >= 60:
            return None
        return float(minutes * 60 + seconds)
    m = _NUM_UNIT.match(text)
    if m:
        return float(m.group(1))
    return None


def split_intent(text: str) -> str | None:
    """是唱歌指令就返回后面那段文本，不是就返回 None。"""
    raw = (text or "").strip()
    if not raw:
        return None
    for pattern in _INTENT_PATTERNS:
        m = pattern.match(raw)
        if m:
            body = m.group(1).strip()
            return body or None
    return None


_BARE_INTENTS = {"点歌", "唱一首", "唱歌", "sing", "唱"}
# 这些是独立的管理指令，别被「点歌XXX」当成歌名
_RESERVED = {"点歌列表", "唱歌配置", "唱歌帮助", "singlist", "singinfo", "singhelp"}


def _reserved(raw: str) -> bool:
    return raw.lstrip("/").strip().lower() in _RESERVED


def is_intent(text: str) -> bool:
    """消息是不是唱歌请求（包括只写了指令没带歌名的情况）。"""
    raw = (text or "").strip()
    if not raw:
        return False
    if _reserved(raw):
        return False
    if split_intent(raw) is not None:
        return True
    return raw.lstrip("/").strip() in _BARE_INTENTS


def parse_request(text: str) -> tuple[str, dict] | None:
    """解析一条唱歌请求，返回 (歌名, opts)；不是唱歌请求返回 None。

    opts 可能包含 start / seconds / ratio，缺的由调用方用配置补。
    """
    body = split_intent(text)
    if _reserved((text or "").strip()):
        return None
    if body is None:
        return None

    clean = body.strip()
    opts: dict = {"start": None, "seconds": None, "ratio": None, "chorus": None, "full": None}

    m_full = _FULL_PREFIX.match(clean)
    if m_full:
        opts["full"] = True
        clean = m_full.group("rest").strip(" ,，")

    m = _RANGE_TAIL.search(clean)
    if m:
        a = _parse_time(m.group("a"))
        b = _parse_time(m.group("b"))
        if a is not None and b is not None and b > a:
            opts["start"] = a
            opts["seconds"] = max(5.0, b - a)
            opts["ratio"] = 0.0
            clean = clean[: m.start()].strip(" ,，")
    else:
        m = _SINGLE_TAIL.search(clean)
        if m:
            a = _parse_time(m.group("a"))
            if a is not None:
                opts["start"] = a
                clean = clean[: m.start()].strip(" ,，")
        if opts["start"] is None:
            m = _KEYWORD_TAIL.search(clean)
            if m:
                kw = m.group("kw").lower()
                if kw in _CHORUS_ALIASES:
                    opts["chorus"] = True
                elif kw in _FULL_ALIASES:
                    opts["full"] = True
                elif kw in _RATIO_ALIASES:
                    opts["ratio"] = _RATIO_ALIASES[kw]
                elif kw in _ZERO_ALIASES:
                    opts["start"] = 0.0
                clean = clean[: m.start()].strip(" ,，")

    name = clean.strip()
    if not name:
        return None
    return name, opts
