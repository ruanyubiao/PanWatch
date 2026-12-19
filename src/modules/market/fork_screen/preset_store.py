"""已保存条件的 MySQL 存储，**条件只在库里，本地不留文件**。

用户 2026-11-29 定稿的存储规则
------------------------------
1. 唯一权威是 MySQL 表 ``panwatch.screen_preset``：不落 ``data/screen_presets/*.json``，
   也不再有「文件是真源、库是副本」的双写。
2. 一条条件 = 一行，**条件内容整份 JSON 存一个字段**（``request``），不再拆成文件里
   的若干小块，读出来直接就是能跑的条件树。
3. **只有一个分数**（``score``），旧的 score1/score2 两段机制废弃；分数也不再写进
   条件名（``_882_220`` 那种后缀退役），名字只承担「人怎么认它」，分数只承担
   「这条条件有多强」，两者互不影响 —— 以前每重算一次分就要改一次名，历史引用
   全断，这个代价已经付过一次。

表结构（``panwatch.screen_preset``）
------------------------------------
======================  ====================================================
name                    条件名（唯一），用户看到的标识，不含分数
request                 完整选股请求（JSON：统计窗口 / 市场 / ST / 条件树 / 截止日）
note                    调度器写的中文备注（人工建的条件为 NULL）
score                   单分数；NULL = 还没评分（不是 0 分，也不当合格）
source                  出身（只记「这条是从哪来的」，不因后续人工修改而改写）
edited_at               人工在「新建条件」里覆盖保存过的时间（NULL = 从没人工改过）
score_at                这个分数算出来的时间（旧分过期看时间即可）
saved_at / updated_at   保存时间 / 最后覆盖时间
======================  ====================================================

来源字段的口径（用户 2026-12-05）
--------------------------------
``source`` 只记录**出身**，永不因为人工修改而改写；人工修改只写 ``edited_at``。
这样两种信息都不会丢：

* ``search`` + ``edited_at`` 非空 = 「自动搜索出来的，我又手动改过」——
  这正是用户问的第三种情况。它不是 ``manual``：出身仍然是搜索，抹掉出身就再也
  看不出这条是不是搜索器刷出来的。
* ``manual`` = 从头手写的，``edited_at`` 恒为 NULL（人工改人工，没有新信息）。

取值见 ``SOURCE_*`` 常量；``source=None`` 走人工路径，由存储层自己推导。

``ensure_schema`` 会顺手把老表迁过来：补 ``score``/``score_at``，删掉
``score1``/``score2``（老表里的两段分不搬到新列 —— 口径完全不同，搬过去就是
拿旧尺子量新身高）。

凭据零复制
----------
口令唯一来源仍是 ``/opt/stock/.env``：systemd 用 ``EnvironmentFile=`` 注入，
cron 里的脚本直接解析同一个文件（:func:`load_env_file`）。两者读的是同一份，
不在代码或数据库里出现第二份口令。
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

#: 默认库名。表名固定 —— 一个库只放本应用自己的表，不碰 ``stock``（行情库）。
DEFAULT_DB_NAME = "panwatch"
DEFAULT_TABLE = "screen_preset"

#: 建表语句（幂等）。字符集用 utf8mb4：条件名里会有中文。
DDL = """
CREATE TABLE IF NOT EXISTS {table} (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  name VARCHAR(64) NOT NULL,
  request JSON NOT NULL,
  note VARCHAR(255) DEFAULT NULL,
  score DECIMAL(6,1) DEFAULT NULL,
  score_at DATETIME DEFAULT NULL,
  prob DECIMAL(6,1) DEFAULT NULL,
  avg_win DECIMAL(8,3) DEFAULT NULL,
  avg_loss DECIMAL(8,3) DEFAULT NULL,
  expct DECIMAL(8,3) DEFAULT NULL,
  n_signals INT DEFAULT NULL,
  source VARCHAR(16) NOT NULL DEFAULT 'manual',
  edited_at DATETIME DEFAULT NULL,
  saved_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_{table}_name (name),
  KEY idx_{table}_saved (saved_at),
  KEY idx_{table}_score (score)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
"""

#: 老名字里的评分后缀（``xg_999_778``）。只在**迁移与兼容读取**时用到：
#: 新写入的条件名不再带分数，分数只存在 ``score`` 列。
SCORE_SUFFIX_RE = re.compile(r"(?:_\d{2,4}){1,2}$")

#: 来源（用户 2026-12-05）。只记出身，不因人工修改而改写。
SOURCE_MANUAL = "manual"      # 在「新建条件」里从头手写
SOURCE_SEARCH = "search"      # 条件搜索 / 推理调度器自动产出
SOURCE_ANALOG = "analog"      # 历史曲线对照把一只票近期形态写成条件
SOURCE_IMPORT = "import"      # 备份导入 / 迁移
SOURCES = (SOURCE_MANUAL, SOURCE_SEARCH, SOURCE_ANALOG, SOURCE_IMPORT)

#: 旧数据回填用的判定：条件搜索产出的名字都带 ``-v12`` 这种版本号后缀。
_VERSIONED_NAME_RE = "-v[0-9]+$"


#: 从环境变量读的键名。全都缺 = 没配置条件库（不是「用默认值连一下试试」）。
ENV_KEYS = ("PRESET_DB_HOST", "PRESET_DB_USER", "PRESET_DB_PASSWORD", "PRESET_DB_NAME")


class StoreError(Exception):
    """存储层错误基类（连不上、SQL 失败）。由 ``presets`` 包成对外的错误。"""


class StoreExists(StoreError):
    """同名条件已存在。"""


class StoreNotFound(StoreError):
    """条件不存在。"""


def strip_score_suffix(name: str) -> str:
    """去掉老名字里的评分后缀（``xg_999_778`` → ``xg``）。

    只给迁移用：把带分后缀的老条件改成干净名字，分数搬进 ``score`` 列。
    新写入的条件名本来就不带后缀，这里返回原值。
    """
    return SCORE_SUFFIX_RE.sub("", name or "") or (name or "")


def load_env_file(path: str | os.PathLike[str]) -> dict[str, str]:
    """读 ``KEY=VALUE`` 形式的 .env（注释、空行、两端引号都处理）。

    cron 里的脚本没有 systemd 的 ``EnvironmentFile``，用同一个文件补齐 —— 口令
    仍然只有一份。
    """
    values: dict[str, str] = {}
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        values[key.strip()] = raw.strip().strip('"').strip("'")
    return values


def db_config(env_path: str | None = None) -> dict[str, Any]:
    """从环境变量（其次 ``/opt/stock/.env``）取连接参数。缺项抛 :class:`StoreError`。"""
    file_values = load_env_file(env_path or os.environ.get("PANWATCH_ENV_FILE") or "/opt/stock/.env")

    def get(key: str, default: str | None = None) -> str | None:
        return os.environ.get(key) or file_values.get(key) or default

    missing = [key for key in ENV_KEYS if not get(key)]
    if missing:
        raise StoreError(f"未配置条件库（缺 {', '.join(missing)}）")
    return {
        "host": get("PRESET_DB_HOST"),
        "port": int(get("PRESET_DB_PORT", "3306") or 3306),
        "user": get("PRESET_DB_USER"),
        "password": get("PRESET_DB_PASSWORD"),
        "database": get("PRESET_DB_NAME", DEFAULT_DB_NAME),
        "table": get("PRESET_DB_TABLE", DEFAULT_TABLE),
    }


class PresetStore(Protocol):
    """存储接口（测试注入内存实现，线上注入 :class:`MysqlPresetStore`）。"""

    def save(
        self,
        name: str,
        request: Any,
        *,
        overwrite: bool,
        note: str | None = None,
        score: float | None = None,
        source: str | None = None,
        edited: bool = False,
    ) -> dict[str, Any]: ...

    def set_score(self, name: str, score: float | None, *, prob: float | None = None,
                  avg_win: float | None = None, avg_loss: float | None = None,
                  expectancy: float | None = None, signals: int | None = None,
                  scored_at: datetime | None = None) -> dict[str, Any]: ...

    def load(self, name: str) -> dict[str, Any]: ...

    def list_all(self) -> list[dict[str, Any]]: ...

    def delete(self, name: str) -> None: ...

    def rename(self, old: str, new: str) -> dict[str, Any]: ...

    def exists(self, name: str) -> bool: ...


class MysqlPresetStore:
    """``screen_preset`` 表的读写。每次操作短连接 —— 条件是低频写入，不需要池。"""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self._config = config or db_config()
        self._ready = False

    # ------------------------------------------------------------ 连接
    @property
    def table(self) -> str:
        return str(self._config.get("table") or DEFAULT_TABLE)

    def _connect(self):
        try:
            import pymysql
            from pymysql.cursors import DictCursor
        except ImportError as exc:  # pragma: no cover - 依赖缺失才会走到
            raise StoreError("缺少 pymysql，无法连接条件库") from exc
        try:
            return pymysql.connect(
                host=self._config["host"],
                port=int(self._config.get("port") or 3306),
                user=self._config["user"],
                password=self._config["password"],
                database=self._config["database"],
                charset="utf8mb4",
                cursorclass=DictCursor,
                autocommit=True,
                connect_timeout=5,
                read_timeout=15,
                write_timeout=15,
            )
        except Exception as exc:  # pymysql 的异常类型随版本变化，统一包一层
            raise StoreError(f"连不上条件库：{exc}") from exc

    def ensure_schema(self) -> None:
        """建表 + 老表迁移（幂等，每次进程只做一次）。"""
        if self._ready:
            return
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(DDL.format(table=self.table))
            # 老表是 score1/score2 两段分：补单分数列，再删掉两段分列。
            # MySQL 8 不支持 ADD COLUMN IF NOT EXISTS，所以查一次 information_schema。
            cursor.execute(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS"
                " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
                (self.table,),
            )
            columns = {str(row["COLUMN_NAME"]).lower() for row in (cursor.fetchall() or [])}
            if "score" not in columns:
                cursor.execute(f"ALTER TABLE {self.table} ADD COLUMN score DECIMAL(6,1) DEFAULT NULL")
            if "score_at" not in columns:
                cursor.execute(f"ALTER TABLE {self.table} ADD COLUMN score_at DATETIME DEFAULT NULL")
            if "prob" not in columns:
                cursor.execute(f"ALTER TABLE {self.table} ADD COLUMN prob DECIMAL(6,1) DEFAULT NULL")
            # 2026-11-30：条件评分改为「p / W / L / E / n」四个数 + 分数，
            # 四个数都要能直接在列表里看到，所以都要落库（不再是只存一个分）。
            for column, ddl in (
                ("avg_win", "DECIMAL(8,3) DEFAULT NULL"),
                ("avg_loss", "DECIMAL(8,3) DEFAULT NULL"),
                ("expct", "DECIMAL(8,3) DEFAULT NULL"),
                ("n_signals", "INT DEFAULT NULL"),
            ):
                if column not in columns:
                    cursor.execute(f"ALTER TABLE {self.table} ADD COLUMN {column} {ddl}")
            for legacy in ("score1", "score2"):
                if legacy in columns:
                    cursor.execute(f"ALTER TABLE {self.table} DROP COLUMN {legacy}")
            # 2026-12-05：来源与「人工改过」。老数据没有出身可查，只能按名字回填：
            # 条件搜索产出的名字都带 -v12 这种版本号后缀，其余按人工创建。
            # 这是推断，不是事实 —— 回填后 edited_at 一律 NULL（谁改过查不到了）。
            if "source" not in columns:
                cursor.execute(
                    f"ALTER TABLE {self.table} ADD COLUMN source VARCHAR(16) NOT NULL DEFAULT 'manual'"
                )
                filled = cursor.execute(
                    f"UPDATE {self.table} SET source = %s WHERE name REGEXP %s",
                    (SOURCE_SEARCH, _VERSIONED_NAME_RE),
                )
                logger.info("来源列已补，按名字后缀回填 %s 条为 search", filled)
            if "edited_at" not in columns:
                cursor.execute(f"ALTER TABLE {self.table} ADD COLUMN edited_at DATETIME DEFAULT NULL")
        self._ready = True

    # ------------------------------------------------------------ 行映射
    @staticmethod
    def _row_to_record(row: dict[str, Any]) -> dict[str, Any]:
        request = row.get("request")
        if isinstance(request, (bytes, bytearray)):
            request = request.decode("utf-8")
        if isinstance(request, str):
            try:
                request = json.loads(request)
            except ValueError:
                request = None
        saved_at = row.get("saved_at")
        if isinstance(saved_at, datetime):
            saved_at = saved_at.isoformat(timespec="seconds")
        score_at = row.get("score_at")
        if isinstance(score_at, datetime):
            score_at = score_at.isoformat(timespec="seconds")
        edited_at = row.get("edited_at")
        if isinstance(edited_at, datetime):
            edited_at = edited_at.isoformat(timespec="seconds")
        source = str(row.get("source") or SOURCE_MANUAL)
        if source not in SOURCES:  # 老数据或手改过库：不认识就按人工，不猜
            source = SOURCE_MANUAL
        raw_score = row.get("score")
        try:
            score = None if raw_score is None else round(float(raw_score), 1)
        except (TypeError, ValueError):
            score = None
        raw_prob = row.get("prob")
        try:
            prob = None if raw_prob is None else round(float(raw_prob), 1)
        except (TypeError, ValueError):
            prob = None

        def _pct(key: str) -> float | None:
            """百分数三列（平均盈利 / 平均亏损 / 期望值）都是百分数，保留 2 位。"""
            raw = row.get(key)
            try:
                return None if raw is None else round(float(raw), 2)
            except (TypeError, ValueError):
                return None

        raw_n = row.get("n_signals")
        try:
            signals = None if raw_n is None else int(raw_n)
        except (TypeError, ValueError):
            signals = None
        return {
            "name": row.get("name"),
            "saved_at": saved_at,
            "request": request,
            "score": score,
            "score_at": score_at,
            "source": source,
            "edited_at": edited_at,
            "prob": prob,
            "avg_win": _pct("avg_win"),
            "avg_loss": _pct("avg_loss"),
            "expectancy": _pct("expct"),
            "signals": signals,
        }

    # ------------------------------------------------------------ CRUD
    def _source_of(self, name: str) -> str | None:
        """这条条件已有的出身；不存在返回 ``None``（用一次短查询，不缓存）。"""
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(f"SELECT source FROM {self.table} WHERE name = %s", (name,))
            row = cursor.fetchone()
        if not row:
            return None
        value = str(row.get("source") or SOURCE_MANUAL)
        return value if value in SOURCES else SOURCE_MANUAL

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
        self.ensure_schema()
        payload = json.dumps(request, ensure_ascii=False)
        now = datetime.now().replace(microsecond=0)
        # saved_at 只在迁移老条件时由调用方指定（保留原始保存时间）
        stamp = (saved_at or now).replace(microsecond=0)
        # 覆盖 = 规则换了，旧分立刻作废：没带新分就写 NULL，绝不让旧分挂在
        # 一条已经变了的条件上（那正是「分数看着挺好、实际早不是同一个条件」的来源）。
        score_at = now if score is not None else None
        # 出身：调用方给了就用（搜索/对照/导入），没给就是人工保存路径 ——
        # 此时出身沿用库里那条，只有「以前没有」才是 manual。
        edited_at = now if edited else None
        if source is None:
            current = self._source_of(name)
            if current is None:
                source = SOURCE_MANUAL
                edited_at = None
            else:
                source = current
                # 人工改人工没有新信息；人工改「机器产出的」才记一笔。
                edited_at = now if current != SOURCE_MANUAL else None
        elif source not in SOURCES:
            raise StoreError(f"未知的条件来源：{source}")
        sql = (
            f"INSERT INTO {self.table}"
            " (name, request, note, score, score_at, saved_at, updated_at, source, edited_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
        )
        if overwrite:
            sql += (
                " ON DUPLICATE KEY UPDATE request = VALUES(request), note = VALUES(note),"
                " score = VALUES(score), score_at = VALUES(score_at),"
                # 规则变了，四个描述量一起作废：留着旧 p/W/L 比留空更误导。
                " prob = NULL, avg_win = NULL, avg_loss = NULL,"
                " expct = NULL, n_signals = NULL,"
                # 出身不参与更新（写死了才不会被后来的覆盖抹掉）；
                # 人工改过的时间只累加、不清空。
                " edited_at = COALESCE(VALUES(edited_at), edited_at),"
                " saved_at = VALUES(saved_at), updated_at = VALUES(updated_at)"
            )
        try:
            with self._connect() as conn, conn.cursor() as cursor:
                cursor.execute(
                    sql,
                    (name, payload, note, score, score_at, stamp, now, source, edited_at),
                )
        except Exception as exc:
            if getattr(exc, "args", (None,))[0] == 1062:
                raise StoreExists(name) from exc
            raise StoreError(f"写入条件失败：{exc}") from exc
        return {
            "name": name,
            "saved_at": stamp.isoformat(timespec="seconds"),
            "request": request,
            "score": None if score is None else round(float(score), 1),
            "score_at": score_at.isoformat(timespec="seconds") if score_at else None,
            "source": source,
            "edited_at": edited_at.isoformat(timespec="seconds") if edited_at else None,
        }

    def set_score(
        self, name: str, score: float | None, *, prob: float | None = None,
        avg_win: float | None = None, avg_loss: float | None = None,
        expectancy: float | None = None, signals: int | None = None,
        scored_at: datetime | None = None
    ) -> dict[str, Any]:
        """只更新分数与四个描述量（条件内容不动）。评分脚本与每日重打分走这里，不再改名。

        ``prob / avg_win / avg_loss / expectancy`` 都是百分数（``60.0`` = 60%），
        ``signals`` 是命中样本数。全部可以为 ``None``（没算出来就不写假数字）。
        """
        self.ensure_schema()
        stamp = (scored_at or datetime.now()).replace(microsecond=0)

        def _num(value: float | None, digits: int) -> float | None:
            return None if value is None else round(float(value), digits)

        try:
            with self._connect() as conn, conn.cursor() as cursor:
                affected = cursor.execute(
                    f"UPDATE {self.table} SET score = %s, score_at = %s, prob = %s,"
                    " avg_win = %s, avg_loss = %s, expct = %s, n_signals = %s,"
                    " updated_at = %s WHERE name = %s",
                    (score, stamp if score is not None else None,
                     _num(prob, 1), _num(avg_win, 3), _num(avg_loss, 3),
                     _num(expectancy, 3),
                     None if signals is None else int(signals),
                     stamp, name),
                )
        except Exception as exc:
            raise StoreError(f"写入分数失败：{exc}") from exc
        if not affected:
            raise StoreNotFound(name)
        return self.load(name)

    def load(self, name: str) -> dict[str, Any]:
        self.ensure_schema()
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                f"SELECT name, request, saved_at, score, score_at, source, edited_at, prob, avg_win, avg_loss, expct, n_signals FROM {self.table} WHERE name = %s",
                (name,),
            )
            row = cursor.fetchone()
        if not row:
            raise StoreNotFound(name)
        return self._row_to_record(row)

    def list_all(self) -> list[dict[str, Any]]:
        self.ensure_schema()
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(
                f"SELECT name, request, saved_at, score, score_at, source, edited_at, prob, avg_win, avg_loss, expct, n_signals FROM {self.table}"
                " ORDER BY saved_at DESC, name DESC"
            )
            rows = cursor.fetchall() or []
        items = []
        for row in rows:
            record = self._row_to_record(row)
            if record["request"] is None:
                logger.debug("跳过没有 request 的条件 %s", record["name"])
                continue
            items.append(record)
        return items

    def delete(self, name: str) -> None:
        self.ensure_schema()
        with self._connect() as conn, conn.cursor() as cursor:
            affected = cursor.execute(f"DELETE FROM {self.table} WHERE name = %s", (name,))
        if not affected:
            raise StoreNotFound(name)

    def rename(self, old: str, new: str) -> dict[str, Any]:
        """改名（分数不跟着动 —— 名字与分数已经解耦）。"""
        self.ensure_schema()
        now = datetime.now().replace(microsecond=0)
        try:
            with self._connect() as conn, conn.cursor() as cursor:
                affected = cursor.execute(
                    f"UPDATE {self.table} SET name = %s, updated_at = %s WHERE name = %s",
                    (new, now, old),
                )
        except Exception as exc:
            if getattr(exc, "args", (None,))[0] == 1062:
                raise StoreExists(new) from exc
            raise StoreError(f"改名失败：{exc}") from exc
        if not affected:
            raise StoreNotFound(old)
        return self.load(new)

    def exists(self, name: str) -> bool:
        self.ensure_schema()
        with self._connect() as conn, conn.cursor() as cursor:
            cursor.execute(f"SELECT 1 FROM {self.table} WHERE name = %s LIMIT 1", (name,))
            return cursor.fetchone() is not None
