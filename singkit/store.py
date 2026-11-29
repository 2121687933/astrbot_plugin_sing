"""唱过的歌的记录，顺手管理音频文件的存放目录。"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class SingRecord:
    id: int
    name: str
    artist: str
    path: str
    seconds: float
    size: int
    time: float
    umo: str = ""

    @property
    def label(self) -> str:
        return f"{self.name} · {self.artist}" if self.artist else self.name


class SingStore:
    def __init__(self, base_dir: str | Path, keep: int = 100):
        self.base = Path(base_dir)
        self.keep = max(10, int(keep or 100))
        self.audio_dir = self.base / "audio"
        self.index_path = self.base / "index.json"
        self.records: list[SingRecord] = []
        self.ensure()
        self.load()

    def ensure(self) -> None:
        self.base.mkdir(parents=True, exist_ok=True)
        self.audio_dir.mkdir(parents=True, exist_ok=True)

    def load(self) -> None:
        if not self.index_path.exists():
            self.records = []
            return
        try:
            raw = json.loads(self.index_path.read_text("utf-8"))
        except Exception:
            self.records = []
            return
        rows = raw.get("items", []) if isinstance(raw, dict) else []
        items: list[SingRecord] = []
        for row in rows:
            try:
                items.append(
                    SingRecord(
                        id=int(row["id"]),
                        name=str(row["name"]),
                        artist=str(row.get("artist", "")),
                        path=str(row["path"]),
                        seconds=float(row.get("seconds", 0.0)),
                        size=int(row.get("size", 0)),
                        time=float(row.get("time", 0.0)),
                        umo=str(row.get("umo", "")),
                    )
                )
            except Exception:
                continue
        self.records = items

    def save(self) -> None:
        payload = {"updated": time.time(), "items": [asdict(r) for r in self.records]}
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.index_path)

    def next_id(self) -> int:
        return max((r.id for r in self.records), default=0) + 1

    def add(self, name: str, artist: str, path: Path, seconds: float, size: int, umo: str = "") -> SingRecord:
        record = SingRecord(
            id=self.next_id(),
            name=name,
            artist=artist,
            path=str(path),
            seconds=float(seconds),
            size=int(size),
            time=time.time(),
            umo=umo,
        )
        self.records.append(record)
        self.trim()
        self.save()
        return record

    def recent(self, limit: int = 10, umo: str = "") -> list[SingRecord]:
        rows = self.records
        if umo:
            rows = [r for r in rows if r.umo == umo] or rows
        return sorted(rows, key=lambda r: -r.time)[: max(1, limit)]

    def get(self, record_id: int) -> SingRecord | None:
        for record in self.records:
            if record.id == record_id:
                return record
        return None

    def trim(self) -> None:
        if len(self.records) <= self.keep:
            return
        keep_ids = {r.id for r in sorted(self.records, key=lambda r: -r.time)[: self.keep]}
        drop = [r for r in self.records if r.id not in keep_ids]
        for record in drop:
            try:
                Path(record.path).unlink(missing_ok=True)
            except Exception:
                pass
        self.records = [r for r in self.records if r.id in keep_ids]

    def total_size(self) -> int:
        total = 0
        for record in self.records:
            try:
                total += Path(record.path).stat().st_size
            except Exception:
                continue
        return total
