"""测试用的内存版条件库（替代真实 MySQL）。

``tests/conftest.py`` 里有一个 autouse fixture 把 ``presets`` 的存储换成它，所以
单测永远不会去连 MySQL —— 也避免「本机没配库」把一批用例搞成 skipped。

行为要和 :class:`preset_store.MysqlPresetStore` 对齐：同名冲突、改名冲突、
按保存时间倒序、单分数（``score``/``score_at``），都照同一套规则。
"""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Any

from src.modules.market.fork_screen import preset_store


class MemoryPresetStore:
    """进程内字典实现，接口与 ``MysqlPresetStore`` 一致。"""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        #: 每次 save/rename 递增，用来断言「保存时间会变新」
        self.tick = 0
        #: 置 True 后在调用时报 StoreError（测存储不可用的分支）
        self.broken = False

    # ------------------------------------------------------------------ 内部
    def _check(self) -> None:
        if self.broken:
            raise preset_store.StoreError("条件库不可用（测试注入）")

    def _stamp(self) -> str:
        self.tick += 1
        # 用递增的序号伪造时间，保证「后保存的更新」
        return f"2026-11-06T10:{self.tick // 60:02d}:{self.tick % 60:02d}"

    # ------------------------------------------------------------------ 接口
    def save(
        self,
        name: str,
        request: Any,
        *,
        overwrite: bool,
        note: str | None = None,
        score: float | None = None,
        saved_at: datetime | None = None,
        source: str | None = None,
        edited: bool = False,
    ) -> dict[str, Any]:
        self._check()
        if name in self.rows and not overwrite:
            raise preset_store.StoreExists(name)
        stamp = saved_at.isoformat(timespec="seconds") if saved_at else self._stamp()
        # 来源口径与 MySQL 实现逐条对齐（preset_store 里的注释是唯一出处）：
        # 出身只记来源、不因人工覆盖而改写；人工改「机器产出的」才记 edited_at。
        existing = self.rows.get(name)
        edited_at = stamp if edited else None
        if source is None:
            if existing is None:
                source = preset_store.SOURCE_MANUAL
                edited_at = None
            else:
                source = existing.get("source") or preset_store.SOURCE_MANUAL
                edited_at = stamp if source != preset_store.SOURCE_MANUAL else None
        elif source not in preset_store.SOURCES:
            raise preset_store.StoreError(f"未知的条件来源：{source}")
        if existing is not None and edited_at is None:
            edited_at = existing.get("edited_at")  # COALESCE：只累加，不清空
        record = {
            "name": name,
            "saved_at": stamp,
            "request": copy.deepcopy(request),
            "note": note,
            # 覆盖保存且不带分数 = 规则换了，旧分作废（与 MySQL 实现同语义）
            "score": None if score is None else round(float(score), 1),
            "score_at": stamp if score is not None else None,
            "source": source,
            "edited_at": edited_at,
        }
        self.rows[name] = record
        return self._public(record)

    def load(self, name: str) -> dict[str, Any]:
        self._check()
        if name not in self.rows:
            raise preset_store.StoreNotFound(name)
        return self._public(self.rows[name])

    def list_all(self) -> list[dict[str, Any]]:
        self._check()
        items = [self._public(row) for row in self.rows.values()]
        items.sort(key=lambda item: (item.get("saved_at") or "", item["name"]), reverse=True)
        return items

    def delete(self, name: str) -> None:
        self._check()
        if name not in self.rows:
            raise preset_store.StoreNotFound(name)
        del self.rows[name]

    def rename(self, old: str, new: str) -> dict[str, Any]:
        self._check()
        if old not in self.rows:
            raise preset_store.StoreNotFound(old)
        if new != old and new in self.rows:
            raise preset_store.StoreExists(new)
        record = self.rows.pop(old)
        record["name"] = new
        record["saved_at"] = self._stamp()
        self.rows[new] = record
        return self._public(record)

    def set_score(self, name: str, score: float | None, *, prob: float | None = None,
                  avg_win: float | None = None, avg_loss: float | None = None,
                  expectancy: float | None = None, signals: int | None = None,
                  scored_at: datetime | None = None) -> dict[str, Any]:
        self._check()
        if name not in self.rows:
            raise preset_store.StoreNotFound(name)
        record = self.rows[name]
        stamp = scored_at.isoformat(timespec="seconds") if scored_at else self._stamp()
        record["score"] = None if score is None else round(float(score), 1)
        record["score_at"] = stamp if score is not None else None
        record["prob"] = None if prob is None else round(float(prob), 1)
        record["avg_win"] = None if avg_win is None else round(float(avg_win), 2)
        record["avg_loss"] = None if avg_loss is None else round(float(avg_loss), 2)
        record["expectancy"] = None if expectancy is None else round(float(expectancy), 2)
        record["signals"] = None if signals is None else int(signals)
        return self._public(record)

    def exists(self, name: str) -> bool:
        self._check()
        return name in self.rows

    # ------------------------------------------------------------------ 辅助
    @staticmethod
    def _public(record: dict[str, Any]) -> dict[str, Any]:
        return {
            "name": record["name"],
            "saved_at": record["saved_at"],
            "request": copy.deepcopy(record["request"]),
            "score": record.get("score"),
            "score_at": record.get("score_at"),
            "prob": record.get("prob"),
            "avg_win": record.get("avg_win"),
            "avg_loss": record.get("avg_loss"),
            "expectancy": record.get("expectancy"),
            "signals": record.get("signals"),
            "source": record.get("source") or preset_store.SOURCE_MANUAL,
            "edited_at": record.get("edited_at"),
        }
