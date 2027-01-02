"""fork: 股票清单里剔掉「已迁移」的旧代码。

背景（2026-11-25 实测）
---------------------
北交所 2026-11-23 起把全部 43x/83x/87x 老代码换成了 92xxxx 新代码。东财的清单接口
至今仍把这批老代码返回，名称后面带「(已切换)」标记 —— 在 PanWatch 的股票清单里就是
248 条永远选不到行情的死标的（其中 244 条与 A 股管道的 stock_info 完全对应）。

为什么改在这里、怎么改
--------------------
上游 ``src/platform/marketdata/stock_list.py`` 是原作者的共享组件，本 fork 不动它：
这里只新增一个文件，在应用启动时给 ``_public_rows`` 套一层过滤器（``install()``），
让清单在对外给出之前就已经干净（上游 ``refresh_stock_list`` / ``get_stock_list``
都经这一个出口）。这样缓存、API、搜索、自选四处的口径必然一致，不需要在每个消费
点各写一遍。

判据用东财自己的标记（名称含「已切换」），不自造规则：标记消失时（说明源端彻底
下线了这批代码）过滤器自动失效，不会留下需要维护的名单。真要有旧代码恢复交易，
东财会去掉标记并给出正常名称，条目自动回到清单里。

一次性清理（已有缓存里的脏条目）
------------------------------
``purge_cache()`` 原地重写 ``data/stock_list_cache.json``，只删这些条目、其余保留，
不触发任何外网请求 —— 缓存不存在或解析失败时不做任何事。用法::

    python -m src.modules.market.fork_catalog --purge      # 清理缓存
    python -m src.modules.market.fork_catalog --list       # 只统计当前数量
"""
from __future__ import annotations

import json
import logging
import os
import time
from functools import wraps

logger = logging.getLogger(__name__)

#: 东财对「代码已切换」的旧标的在名称后加的标记。
RETIRED_MARK = "已切换"


def is_retired(item: dict) -> bool:
    """这条清单项是不是已迁移的旧代码（东财名称带「已切换」）。"""
    return RETIRED_MARK in str(item.get("name") or "")


def _filter(items: list[dict]) -> list[dict]:
    kept = [x for x in items if not is_retired(x)]
    if len(kept) != len(items):
        logger.info("[fork] 股票清单剔除已迁移旧代码 %d 条", len(items) - len(kept))
    return kept


def install() -> bool:
    """给清单出口 ``_public_rows`` 套上过滤器。重复调用无副作用。返回是否本次生效。"""
    from src.platform.marketdata import stock_list

    real = getattr(stock_list, "_public_rows", None)
    if real is None:
        logger.warning("[fork] 上游 stock_list 无 _public_rows，股票清单过滤器未装载")
        return False
    if getattr(real, "_fork_retired_filter", False):
        return False

    @wraps(real)
    def _public(rows, *args, **kwargs):
        return _filter(real(rows, *args, **kwargs))

    setattr(_public, "_fork_retired_filter", True)
    stock_list._public_rows = _public
    logger.info("[fork] 股票清单过滤器已装载（剔除名称含「%s」的旧代码）", RETIRED_MARK)
    return True


def purge_cache() -> tuple[int, int]:
    """原地清理缓存文件里的旧代码条目，返回 (删掉条数, 剩余条数)。"""
    from src.platform.marketdata.stock_list import CACHE_FILE

    if not os.path.exists(CACHE_FILE):
        return (0, 0)
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        stocks = data["stocks"]
    except (json.JSONDecodeError, KeyError, OSError):
        logger.warning("[fork] 缓存文件不可解析，跳过清理：%s", CACHE_FILE)
        return (0, 0)

    kept = _filter(stocks)
    if len(kept) == len(stocks):
        return (0, len(kept))
    data["stocks"] = kept
    data["ts"] = time.time()
    tmp = f"{CACHE_FILE}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, CACHE_FILE)
    return (len(stocks) - len(kept), len(kept))


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="fork: 股票清单旧代码清理")
    ap.add_argument("--purge", action="store_true", help="原地清理缓存文件")
    ap.add_argument("--list", action="store_true", help="只统计")
    args = ap.parse_args()

    if args.purge:
        removed, left = purge_cache()
        print(f"缓存已清理：删掉 {removed} 条，剩余 {left} 条")
    elif args.list:
        from src.platform.marketdata.stock_list import _load_cache

        cached = _load_cache(allow_stale=True) or []
        print(f"缓存 {len(cached)} 条，其中旧代码 {sum(1 for x in cached if is_retired(x))} 条")
    else:
        ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
