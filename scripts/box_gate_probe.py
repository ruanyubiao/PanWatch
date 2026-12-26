"""单日归因：box 链路里是哪一道闸把命中数压到 0。

做法：同一天（默认最新交易日）跑十几次真实引擎（``service.run_screen``），
每次只放开一个参数，看命中有没有动。谁放开后总数跳起来，谁就是瓶颈。

注意：这里只做**归因**，不改条件；每个变体都是真实求值，不是估算。
"""

from __future__ import annotations

import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402
from src.modules.market.fork_screen.service import run_screen  # noqa: E402


def req(params: dict, markets: list[str] | None = None) -> ScreenRequest:
    return ScreenRequest.model_validate(
        {
            "trading_days": 30,
            "markets": markets or ["sh", "sz", "cyb", "kcb"],
            "include_st": False,
            "rule": {
                "type": "group",
                "id": "root",
                "operator": "AND",
                "children": [{"type": "condition", "id": "c1", "name": "box", "params": params}],
            },
        }
    )


VARIANTS: list[tuple[str, dict]] = [
    ("默认参数", {}),
    ("放开前置下跌 pre_drop=0", {"pre_drop_pct": 0}),
    ("放开插针 spike=0", {"spike_pct": 0}),
    ("放开振幅 amp 3–50", {"amp_min": 3, "amp_max": 50}),
    ("放开净位移 max_disp=40", {"max_disp": 40}),
    ("放开中段 mid_ratio=30", {"mid_ratio": 30}),
    ("放开摆动 swing=2/min_touch=1", {"swing": 2, "min_touch": 1}),
    ("放开回踩容差 retest_tol=10", {"retest_tol_pct": 10}),
    ("放开回踩不破位 hold=8", {"retest_hold_pct": 8}),
    ("放开突破量能上限 cap=0", {"brk_amt_cap_x": 0}),
    ("放开突破幅度 brk=0/chg=1", {"brk_pct": 0, "brk_chg_pct": 1}),
    ("不要回踩 require_retest=false", {"require_retest": False}),
    ("超大盘也做 cap_large=20000", {"cap_large_yi": 20000}),
]

#: 全市场一次跑会占 500MB+：2026-12-03 用它跑全市场时把云上 mysqld 挤到 OOM
#: （服务抖了 20 秒）。所以默认只跑沪市，并建议配 ``ulimit -v`` 用。
MAX_MARKETS_DEFAULT = ["sh"]


def main() -> int:
    asof = dt.date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else None
    markets = sys.argv[2].split(",") if len(sys.argv) > 2 else MAX_MARKETS_DEFAULT
    print(f"市场={','.join(markets)}（全市场会占 500MB+，云上 4G 机器别一次全跑）", flush=True)
    for label, params in VARIANTS:
        try:
            body = run_screen(req(params, markets), asof=asof)
        except Exception as exc:  # noqa: BLE001 - 归因脚本，出错就打印
            print(f"{label:<34} ERROR {type(exc).__name__}: {exc}", flush=True)
            continue
        print(
            f"{label:<34} 命中 {body['total']:>5}  候选 {body['stats']['candidates']:>5}  "
            f"asof {body['asof']}  耗时 {body['stats']['elapsed_ms']}ms",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
