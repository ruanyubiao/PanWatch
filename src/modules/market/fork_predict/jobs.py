"""模型预测的手动触发（推理本体在 A 股管道的 /opt/stock 里，这里只负责排队起进程）。

为什么是子进程 + 独立 cgroup
--------------------------
``predict_daily.py`` 用 ``venv-ml``（lightgbm）跑全市场横截面，1–3 分钟，不能占着
uvicorn 的事件循环；起在独立 cgroup 里（``fork_jobs.spawn`` → ``systemd-run``），
重启 panwatch 不会把跑了一半的推理杀掉。同一天已经在跑就跳过（单飞），不开第二个
全市场面板 —— 4C4G 上两个一起跑容易把 mysqld 挤到 OOM。

路径
----
默认 ``/opt/stock``（云端部署位置），本地/别的机器可用环境变量
``STOCK_PIPELINE_ROOT`` 覆盖。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

JOB_ID = "predict_daily"
ENV_STOCK_ROOT = "STOCK_PIPELINE_ROOT"


def stock_root() -> Path:
    return Path(os.environ.get(ENV_STOCK_ROOT) or "/opt/stock")


def _log_dir() -> Path:
    return Path(os.environ.get("DATA_DIR") or "/opt/PanWatch/data") / "logs"


def spawn_predict(date: Optional[str] = None) -> dict[str, Any]:
    """起一个 ``predict_daily.py`` 进程，返回 ``fork_jobs.spawn`` 的结果。

    ``date`` 为空 = 让脚本自己取最新交易日。返回 ``{"mode", "unit", "pid"}``，
    ``mode`` 为 ``skipped`` 表示同一天的 unit 还在跑（没起第二个）。
    """
    root = stock_root()
    py = root / "venv-ml" / "bin" / "python"
    script = root / "bin" / "predict_daily.py"
    if not py.is_file():
        raise FileNotFoundError(f"缺少推理环境：{py}")
    if not script.is_file():
        raise FileNotFoundError(f"预测脚本不存在：{script}")

    cmd = [str(py), str(script)]
    if date:
        cmd += ["--date", date]
    token = (date or "latest").replace("-", "")

    from .. import fork_jobs

    return fork_jobs.spawn(
        JOB_ID,
        cmd,
        log_path=_log_dir() / f"predict-{date or 'latest'}.log",
        app_root=root,
        token=token,
    )


__all__ = ["JOB_ID", "stock_root", "spawn_predict"]
