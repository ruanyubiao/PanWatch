"""PanWatch 源码根包。

MySQL -> SQLite 兼容层必须在**任何** ``import pymysql`` 之前装上，否则模块
顶层那几处 ``import pymysql`` 会先拿到真驱动，后面再 install 也没用。
放在这里是因为它是所有 ``import src.xxx`` 的唯一必经点：
app（uvicorn）、scripts、测试都从这里进。

装不上时静默退回原 pymysql 行为（``STOCK_DB_ENGINE=mysql`` 或兼容层文件缺失），
不让一个可选的存储后端把进程启动打挂。
"""
from __future__ import annotations


def _install_sqlite_compat() -> bool:
    try:
        from src.platform.persistence.sqlite_compat import install

        return bool(install())
    except Exception:  # noqa: BLE001
        return False


_INSTALLED = _install_sqlite_compat()
