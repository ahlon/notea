#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
语雀小记工具 · 共享基础模块
============================

被包内 cli.py、export.py、fetch.py 共同引用，
集中存放路径常量、时区、月份工具、单页抓取 JS 与数据库读写，
避免两个模块各维护一份相同实现。

本模块不依赖其他项目内模块，也不依赖第三方库。
"""
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path

# ---------- 路径默认值 ----------

# 默认数据目录：固定在用户主目录下 ~/.notea，与代码/包安装位置解耦（pipx 隔离安装时不会写进 venv）
# 可用环境变量 NOTEA_HOME 整体指定数据根目录（兼容旧变量 YUQUE_NOTES_HOME）
_DEFAULT_DATA_HOME = Path.home() / ".notea"
_LEGACY_DATA_HOME = Path.home() / ".yuque-notes-helper"


def _migrate_legacy_data_home():
    """首次以 notea 运行时，把旧版 ~/.notea 数据目录原地迁移到 ~/.notea。"""
    if not _DEFAULT_DATA_HOME.exists() and _LEGACY_DATA_HOME.is_dir():
        try:
            os.rename(str(_LEGACY_DATA_HOME), str(_DEFAULT_DATA_HOME))
        except OSError:
            import shutil
            shutil.move(str(_LEGACY_DATA_HOME), str(_DEFAULT_DATA_HOME))
    # 数据库文件统一更名为 notea.db
    legacy_db = _DEFAULT_DATA_HOME / "data" / "notea.db"
    new_db = _DEFAULT_DATA_HOME / "data" / "notea.db"
    if legacy_db.exists() and not new_db.exists():
        os.rename(str(legacy_db), str(new_db))


_migrate_legacy_data_home()

DATA_HOME = Path(os.environ.get("NOTEA_HOME") or os.environ.get("YUQUE_NOTES_HOME")
                 or str(_DEFAULT_DATA_HOME)).expanduser()
DEFAULT_DB = DATA_HOME / "data" / "notea.db"
DEFAULT_OUT = DATA_HOME / "exports"
DEFAULT_LOG = DATA_HOME / "data" / "SYNC_LOG.md"

CST = timezone(timedelta(hours=8))


def load_local_config():
    """读取本地私有配置 ~/.notea/config.json（不进 git），不存在返回空字典。"""
    import json
    cfg_file = DATA_HOME / "config.json"
    if cfg_file.exists():
        try:
            return json.loads(cfg_file.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def default_repo():
    """目标知识库优先级：环境变量 NOTEA_REPO > 本地 config.json 的 repo > None。"""
    repo = (os.environ.get("NOTEA_REPO") or "").strip()
    if repo:
        return repo
    return (load_local_config().get("repo") or "").strip() or None


# ---------- 语雀接口参数 ----------

API_BASE = "https://www.yuque.com/api/modules/note/notes/NoteController/index"
DEFAULT_LIMIT = 20            # 语雀 API 单页上限（超过返回 422）
DEFAULT_ORDER = "content_updated_at"   # 接口默认排序（按更新时间降序）
CREATED_ORDER = "created_at"           # 期望的创建时间排序（服务端未必支持）
REQUEST_INTERVAL = 1.2        # 请求间隔（秒），≥1 秒避免限流

# 单页抓取 JS：在已登录语雀的页面上下文里执行，fetch 携带 cookie
PAGE_JS_TEMPLATE = r"""
(async () => {
  const offset = %(offset)d;
  const limit = %(limit)d;
  const url = '%(api)s?offset=' + offset + '&q=&filter_type=all&status=0&merge_dynamic_data=0&order=%(order)s&with_pinned_notes=true&limit=' + limit;
  const r = await fetch(url, {credentials: 'include'});
  if (!r.ok) return JSON.stringify({error: 'http_' + r.status});
  const j = await r.json();
  const notes = (j.notes || []).map(n => ({
    id: n.id,
    created_at: n.created_at,
    updated_at: n.updated_at,
    published_at: n.published_at,
    tags: JSON.stringify(n.tags || []),
    word_count: n.word_count,
    content: n.content ? n.content.abstract : null
  }));
  return JSON.stringify({has_more: j.has_more === true, notes: notes});
})()
"""


def build_page_js(offset, limit=DEFAULT_LIMIT, api=API_BASE, order=DEFAULT_ORDER):
    """构造单页抓取 JS 字符串"""
    return PAGE_JS_TEMPLATE % {
        "offset": offset, "limit": limit, "api": api, "order": order
    }


# ---------- 月份与时间 ----------

def normalize_month(text):
    """将 YYYY-MM / YYYY-MM-DD 归一化为 YYYY-MM；空值返回 None"""
    if not text:
        return None
    s = str(text).strip()
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})(?:[-/.](\d{1,2}))?", s)
    if not m:
        raise ValueError("时间格式不正确：%s（支持 YYYY-MM 或 YYYY-MM-DD）" % text)
    year = int(m.group(1))
    month = int(m.group(2))
    day = m.group(3)
    if not 1 <= month <= 12:
        raise ValueError("月份超出范围：%s" % text)
    if day is not None and not 1 <= int(day) <= 31:
        raise ValueError("日期超出范围：%s" % text)
    return "%04d-%02d" % (year, month)


def month_label(month_key):
    """YYYY-MM → YYYY年MM月"""
    y, m = month_key.split("-")
    return "%s年%s月" % (y, m)


def describe_period(start, end):
    """时间段的中文描述"""
    if start and end:
        return "%s 至 %s" % (month_label(start), month_label(end))
    if start:
        return "%s 起" % month_label(start)
    if end:
        return "截至 %s" % month_label(end)
    return ""


def month_range_utc(start_month=None, end_month=None):
    """
    把 YYYY-MM 区间转换为 UTC 时间范围 [lo, hi)（按北京时间归月）。

    返回 (lo, hi)，任一为 None 表示该侧不限制。
    """
    lo = hi = None
    if start_month:
        y, m = (int(x) for x in start_month.split("-"))
        lo = datetime(y, m, 1, tzinfo=CST).astimezone(timezone.utc)
    if end_month:
        y, m = (int(x) for x in end_month.split("-"))
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        hi = datetime(ny, nm, 1, tzinfo=CST).astimezone(timezone.utc)
    return lo, hi


def parse_ts(ts):
    """解析 UTC ISO8601 字符串为北京时间 datetime；失败返回 None"""
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(CST)
    except Exception:
        return None


def now_cst():
    """当前北京时间"""
    return datetime.now(CST)


# ---------- 数据库 ----------

CREATE_TABLE_SQL = """CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY,
  created_at TEXT,
  updated_at TEXT,
  published_at TEXT,
  tags TEXT,
  word_count INTEGER,
  content TEXT
)"""

COLUMNS = ("id", "created_at", "updated_at", "published_at",
           "tags", "word_count", "content")


def init_db(db_path):
    """初始化数据库表（幂等），返回连接"""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute(CREATE_TABLE_SQL)
    conn.commit()
    return conn


def _to_row(note):
    """把一条接口数据规整为可直接入库的行（tags 序列化、类型收敛）"""
    row = []
    for col in COLUMNS:
        val = note.get(col)
        if col == "tags":
            if val is None:
                val = "[]"
            elif not isinstance(val, str):
                val = json.dumps(val, ensure_ascii=False)
        elif col == "word_count":
            val = int(val) if isinstance(val, (int, float)) else 0
        elif col == "id":
            val = int(val)
        row.append(val)
    return tuple(row)


TRUNC_MARK = "note-viewmore"   # 列表接口对长小记的截断标记


def looks_truncated(content):
    """判断正文是否只是列表摘要（被 note-viewmore 标记截断）"""
    return bool(content) and TRUNC_MARK in content


def save_notes(conn, notes):
    """
    批量写入小记（按 id 幂等），返回写入条数。

    防降级：列表接口对长小记只给截断摘要，若库内已有未被截断的完整正文，
    则保留旧正文、只更新时间与标签等元数据，避免完整内容被摘要覆盖掉。
    """
    if not notes:
        return 0
    rows = [_to_row(n) for n in notes]
    ids = [r[0] for r in rows]
    placeholders = ",".join("?" * len(ids))
    old = {i: c for i, c in conn.execute(
        "SELECT id, content FROM notes WHERE id IN (%s)" % placeholders, ids)}

    # 降级通道（如 MCP list 只给纯文本短预览）标记 _preview_only，避免覆盖库内更长的正文
    preview_only_ids = {n.get("id") for n in notes if n.get("_preview_only")}
    replace_rows, metadata_only = [], []
    for r in rows:
        prev = old.get(r[0])
        new_len = len(r[6] or "")
        if prev and r[0] in preview_only_ids and len(prev) > new_len:
            metadata_only.append(r)
        elif looks_truncated(r[6]) and prev and not looks_truncated(prev):
            metadata_only.append(r)
        else:
            replace_rows.append(r)

    if replace_rows:
        conn.executemany(
            "INSERT OR REPLACE INTO notes VALUES (?,?,?,?,?,?,?)", replace_rows
        )
    if metadata_only:
        conn.executemany(
            "UPDATE notes SET created_at=?, updated_at=?, "
            "published_at=COALESCE(?, published_at), "
            "tags=?, word_count=? WHERE id=?",
            [(r[1], r[2], r[3], r[4], r[5], r[0]) for r in metadata_only],
        )
    conn.commit()
    return len(rows)


def db_snapshot(conn):
    """返回 (总条数, 最新更新时间-北京时间字符串)"""
    total = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    latest = conn.execute("SELECT MAX(updated_at) FROM notes").fetchone()[0]
    dt = parse_ts(latest)
    return total, (dt.strftime("%Y-%m-%d %H:%M") if dt else "-")


# ---------- 同步日志 ----------

LOG_HEADER = """# 语雀小记同步日志

每次抓取结束后自动追加一行，用于回看抓取时间线。时间为北京时间。

| 同步时间 | 方式 | 扫描 | 新增 | 库内条数 | 最新更新 | 备注 |
|---|---|---|---|---|---|---|
"""


def append_sync_log(time_text="", mode="-", scanned=0, added=0,
                    total=None, latest="-", note="", path=None):
    """
    追加一条同步记录到 Markdown 日志（data/SYNC_LOG.md）。

    只做追加，不改写历史行；文件不存在时自动写入表头。
    任何异常都静默返回 False，绝不影响抓取主流程。
    """
    path = Path(path) if path else DEFAULT_LOG
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fresh = not path.exists() or path.stat().st_size == 0
        line = "| %s | %s | %s | %s | %s | %s | %s |\n" % (
            time_text or now_cst().strftime("%Y-%m-%d %H:%M"),
            mode, scanned, added,
            "-" if total is None else total, latest, note or "-",
        )
        with path.open("a", encoding="utf-8") as f:
            if fresh:
                f.write(LOG_HEADER)
            f.write(line)
        return True
    except Exception:
        return False


def backup_database(db_path=None, keep=3):
    """在写库前备份本地 sqlite，滚动保留最近 keep 份。

    - 使用 sqlite3 在线备份 API，WAL 模式下也能拷出完整一致的快照；
    - 数据库不存在、为空文件、或 notes 表还没有数据时不备份（避免空库顶掉好快照）；
    - 备份存放在数据库同级的 backups/ 目录（默认 ~/.notea/data/backups/）。
    返回：备份文件 Path，未备份时返回 None。
    """
    import sqlite3
    from datetime import datetime as _dt

    db = Path(db_path) if db_path else DEFAULT_DB
    if not db.exists() or db.stat().st_size == 0:
        return None

    src = sqlite3.connect(str(db))
    try:
        tables = {r[0] for r in src.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "notes" not in tables:
            return None
        n = src.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
        if n == 0:
            return None

        bdir = db.parent / "backups"
        bdir.mkdir(parents=True, exist_ok=True)
        dest = bdir / ("yuque_notes-%s.db" % _dt.now().strftime("%Y%m%d-%H%M%S"))
        seq = 1
        while dest.exists():
            dest = bdir / ("yuque_notes-%s-%d.db" % (_dt.now().strftime("%Y%m%d-%H%M%S"), seq))
            seq += 1
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()

    # 滚动清理：按修改时间保留最新 keep 份
    snaps = sorted(bdir.glob("*.db"), key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
    for old in snaps[max(1, int(keep)):]:
        try:
            old.unlink()
        except OSError:
            pass
    return dest
