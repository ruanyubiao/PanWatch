#!/usr/bin/env python3
"""把一个条件 JSON 导出文件导入 ``panwatch.screen_preset``（灾难恢复用）。

存储规则（2026-11-29 定稿）：**条件只在库里，本地不留文件**。所以这个脚本不是
「日常读写路径」，只有两种场景用：

1. 换机器 / 库被误清 —— 把备份的 JSON 灌回去；
2. 人工批量建条件 —— 先在本地写一份 JSON，一次导入，导完文件就可以扔掉。

接受的输入（两种都认）::

    [{"name": "e11191720", "request": {...}, "score": 32.8}, ...]
    {"items": [{"name": ..., "request": ..., "score": ...}, ...]}

``request`` 必须是完整的选股请求（整份 JSON 存在一个字段里）。``score`` 可省略
—— 省略就是「还没评分」（NULL），不是 0 分。``saved_at`` 可以带，用来保留原始
保存时间；不带就用当前时间。

用法::

    python3 scripts/preset_import.py dump.json             # 只看计划
    python3 scripts/preset_import.py dump.json --apply     # 真写库

导入是幂等的：同名条件覆盖（``overwrite=True``），中断后重跑不会产生重复行。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if os.environ.get("PANWATCH_ROOT"):
    ROOT = Path(os.environ["PANWATCH_ROOT"])


def _ensure_src_on_path() -> None:
    """源码根进 ``sys.path``（服务器上脚本在 ``/opt/PanWatch/scripts``、源码在 ``app/``）。"""
    for base in (ROOT, ROOT / "app"):
        if (base / "src").is_dir() and str(base) not in sys.path:
            sys.path.insert(0, str(base))


_ensure_src_on_path()

from src.modules.market.fork_screen import preset_store  # noqa: E402


def parse_saved_at(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.fromisoformat(raw).replace(tzinfo=None, microsecond=0)
    except ValueError:
        return None


def load_dump(path: Path) -> list[dict[str, Any]]:
    """读导出文件，返回规整后的记录列表（坏行跳过并在 stderr 说明）。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise SystemExit("导出文件格式不对：需要 JSON 数组，或 {\"items\": [...]}")
    records: list[dict[str, Any]] = []
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict):
            print(f"  跳过第 {index} 项：不是对象", file=sys.stderr)
            continue
        name = str(item.get("name") or "").strip()
        request = item.get("request")
        if not name or not isinstance(request, dict):
            print(f"  跳过第 {index} 项：缺 name 或 request 不是对象", file=sys.stderr)
            continue
        score = item.get("score")
        try:
            score = None if score is None else round(float(score), 1)
        except (TypeError, ValueError):
            score = None
        records.append(
            {
                "name": name,
                "request": request,
                "score": score,
                "saved_at": parse_saved_at(item.get("saved_at")),
                # 2026-12-09：四个描述量必须一起带过来（见 main() 里的说明）。
                "prob": _num(item.get("prob"), 1),
                "avg_win": _num(item.get("avg_win"), 3),
                "avg_loss": _num(item.get("avg_loss"), 3),
                "expectancy": _num(item.get("expectancy"), 3),
                "signals": _num(item.get("signals"), 0, integer=True),
                "score_at": item.get("score_at"),
                "source": item.get("source"),
            }
        )
    return records


def _num(raw: Any, digits: int, *, integer: bool = False) -> Any:
    """备份里的数字可能带小数点也可能带单位噪声；转不了就当「没有」。"""
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return int(round(value)) if integer else round(value, digits)


def main() -> int:
    parser = argparse.ArgumentParser(description="把条件 JSON 导入条件库")
    parser.add_argument("path", help="导出文件（JSON）")
    parser.add_argument("--apply", action="store_true", help="真写库（默认只看计划）")
    args = parser.parse_args()

    path = Path(args.path)
    if not path.is_file():
        print(f"文件不存在：{path}", file=sys.stderr)
        return 1

    records = load_dump(path)
    print(f"读入 {len(records)} 条条件：{path}")
    for item in records:
        score = "—" if item["score"] is None else f"{item['score']}"
        print(f"  {item['name']}  分 {score}")

    if not args.apply:
        print("\n只看了计划，没写库。加 --apply 真正导入。")
        return 0

    store = preset_store.MysqlPresetStore()
    ok = failed = 0
    for item in records:
        try:
            store.save(
                item["name"],
                item["request"],
                overwrite=True,
                score=item["score"],
                saved_at=item["saved_at"],
                source=item.get("source") or preset_store.SOURCE_IMPORT,
            )
            # 2026-12-09：四个描述量（p/W/L/E）+ 样本数必须一起搬回去。
            # 之前只搬 score，导回来的条件全部变成「未评分」—— 判定拿不到 prob，
            # 一律 unknown，页面显示「待观察」，股票推荐也筛不出来，而且不报错。
            # 备份文件里这些列都有，丢了纯属搬运漏了。
            if item.get("prob") is not None and item.get("signals") is not None:
                store.set_score(
                    item["name"],
                    item["score"],
                    prob=item["prob"],
                    avg_win=item.get("avg_win"),
                    avg_loss=item.get("avg_loss"),
                    expectancy=item.get("expectancy"),
                    signals=item["signals"],
                    scored_at=parse_saved_at(item.get("score_at")),
                )
            ok += 1
        except preset_store.StoreError as exc:
            failed += 1
            print(f"  导入失败 {item['name']}：{exc}", file=sys.stderr)
    print(f"\n导入完成：成功 {ok}，失败 {failed}")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
