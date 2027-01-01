import sqlite3
import threading
import os
import json
import logging
import shutil
import sys
import time
from datetime import datetime

class UserPlatform:
    BLive = 0

class SongQuestStatus:
    Quested = 0
    Finished = 1
    Cancelled = 2

class PlaylistTagType:
    Custom = 0
    BiliSuperchatPrice = 1
    BiliGuardLevel = 2
    GiftName = 3
    GiftPrice = 4
    Language = 5
    Learning = 6
    Alias = 7

PREDEFINED_LANGUAGES = ["国语", "粤语", "日语", "英语", "韩语", "吴语", "法语", "德语", "意大利语"]

# ---- 路径 ----
APP_NAME = "Stage"
log = logging.getLogger("db")


def _program_root() -> str:
    # 返回可分发程序的根目录；打包后使用可执行文件所在目录。
    # PyInstaller 会设置 sys.frozen，pyside6-deploy 使用的 Nuitka 则会在模块全局提供 __compiled__。两种发行形态都必须以 exe 所在目录为根，不能依赖启动时的工作目录或临时解压目录。
    if getattr(sys, "frozen", False) or globals().get("__compiled__"):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


PROGRAM_ROOT = _program_root()


def program_path(*parts: str) -> str:
    # 返回程序包内资源的绝对路径；调用方只需提供相对片段。
    root = getattr(sys, "_MEIPASS", PROGRAM_ROOT) if parts and parts[0] in ("web", "vendor") else PROGRAM_ROOT
    return os.path.normpath(os.path.join(root, *parts))


def resolve_program_path(value: str | None, default_relative: str) -> str:
    # 解析可选路径，未写盘符的值始终相对程序根目录。
    #
    # 这样无论从快捷方式、终端还是双击启动，``STAGE_DATA_DIR=config-test``都指向当前程序旁的目录，而不会意外落到调用者的工作目录。
    candidate = os.path.expanduser(str(value or default_relative))
    if not os.path.isabs(candidate):
        candidate = os.path.join(PROGRAM_ROOT, candidate)
    return os.path.normpath(os.path.abspath(candidate))


DATA_DIR = resolve_program_path(os.environ.get("STAGE_DATA_DIR"), "config")
# 队列与历史使用独立数据库：当前队列文件会频繁写入，历史文件保持相对稳定，便于备份、迁移和排查，也避免大历史表拖慢舞台的活跃队列查询。
QUEUE_DB_PATH = os.path.join(DATA_DIR, "queue.db")
HISTORY_DB_PATH = os.path.join(DATA_DIR, "history.db")
# DB_PATH 保持为当前队列库，兼容现有业务层的 get_conn() 调用。
DB_PATH = QUEUE_DB_PATH
_STAGE_DB_PATH = os.path.join(DATA_DIR, "Stage.db")
_LEGACY_DATA_DIR_ENV = "STAGE_LEGACY_DATA_DIR"
_LEGACY_DB_NAME = "SongChan.db"
_CONFIG_STORE_NAME = "StageConfig"
_LEGACY_CONFIG_STORE_NAME = "SongChanConfig"


def legacy_data_dir() -> str:
    # 返回可选旧数据根。环境变量允许发行版或用户指定其他旧安装位置。
    configured = os.environ.get(_LEGACY_DATA_DIR_ENV)
    if configured:
        return resolve_program_path(configured, "legacy-data")
    return os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Reito", "SongChan")


def legacy_db_path() -> str:
    return os.path.join(legacy_data_dir(), _LEGACY_DB_NAME)


def migrate_legacy_runtime_data() -> dict:
    # 首次启动时安全复制旧运行数据到 ``config``，不删除原文件。
    #
    # SQLite 的 backup API 会包含 WAL 中已提交的事务，因此即使旧实例仍在运行，也不会得到不一致的数据库副本。只有目标数据库尚不存在时才迁移，防止以后启动时把已经不再需要的旧数据覆盖回来。
    result = {"migrated": False, "reason": ""}
    # 显式数据根用于调试、测试或可移动部署。它必须保持完全隔离，不能把默认旧目录的数据悄悄带入该位置。
    if os.environ.get("STAGE_DATA_DIR"):
        result["reason"] = "explicit-data-dir"
        return result
    # 已迁入的旧 Stage.db 会在 init_db() 中拆分为 queue.db/history.db，此时不得再用来源目录覆盖已存在的数据，避免丢失当前内容。
    if os.path.exists(DB_PATH) or os.path.exists(_STAGE_DB_PATH):
        result["reason"] = "target-exists"
        return result
    source_dir = legacy_data_dir()
    source_db = legacy_db_path()
    if not os.path.isfile(source_db):
        result["reason"] = "legacy-missing"
        return result
    if os.path.abspath(source_db) == os.path.abspath(DB_PATH):
        result["reason"] = "same-path"
        return result

    os.makedirs(DATA_DIR, exist_ok=True)
    source = target = None
    try:
        source = sqlite3.connect(source_db)
        target = sqlite3.connect(DB_PATH)
        source.backup(target)
        target.commit()
    except Exception:
        try:
            if target is not None:
                target.close()
        finally:
            if source is not None:
                source.close()
        try:
            if os.path.exists(DB_PATH):
                os.remove(DB_PATH)
        except OSError:
            pass
        raise
    finally:
        if target is not None:
            try:
                target.close()
            except Exception:
                pass
        if source is not None:
            try:
                source.close()
            except Exception:
                pass

    # 主题、背景资源和既有日志一起迁移；运行锁与 SQLite WAL/SHM 均属瞬态文件，不能复制到新位置。
    copied = []
    for name in ("theme", "logs"):
        source_item = os.path.join(source_dir, name)
        if not os.path.isdir(source_item):
            continue
        target_item = os.path.join(DATA_DIR, name)
        shutil.copytree(source_item, target_item, dirs_exist_ok=True)
        copied.append(name)
    result.update({"migrated": True, "assets": copied})
    log.info("旧运行数据迁移完成 target=%s assets=%s", DATA_DIR, ",".join(copied) or "-")
    return result

_local = threading.local()
_history_local = threading.local()
_storage_split_lock = threading.Lock()
_storage_split_checked = False


def _configure_connection(conn: sqlite3.Connection, foreign_keys=True):
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    if foreign_keys:
        conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _ensure_storage_split():
    # 从早期单文件 Stage.db 一次性拆出 queue.db 与 history.db。
    global _storage_split_checked
    if _storage_split_checked:
        return
    with _storage_split_lock:
        if _storage_split_checked:
            return
        os.makedirs(DATA_DIR, exist_ok=True)
        history_was_missing = not os.path.exists(HISTORY_DB_PATH)
        if not os.path.exists(QUEUE_DB_PATH) and os.path.isfile(_STAGE_DB_PATH):
            source = target = None
            try:
                source = sqlite3.connect(_STAGE_DB_PATH)
                target = sqlite3.connect(QUEUE_DB_PATH)
                source.backup(target)
                target.commit()
            finally:
                if target is not None:
                    target.close()
                if source is not None:
                    source.close()

        history = _configure_connection(sqlite3.connect(HISTORY_DB_PATH), foreign_keys=False)
        try:
            history.executescript(HISTORY_SCHEMA)
            history.commit()
        finally:
            history.close()

        # 只有首次创建 history.db 时才从队列库搬出已有历史，防止程序重启时重复导入。保留原 Stage.db 作为非运行时的安全回退副本。
        if history_was_missing and os.path.exists(QUEUE_DB_PATH):
            queue = _configure_connection(sqlite3.connect(QUEUE_DB_PATH))
            history = _configure_connection(sqlite3.connect(HISTORY_DB_PATH), foreign_keys=False)
            try:
                exists = queue.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='SongQuests'"
                ).fetchone()
                if exists is not None:
                    rows = queue.execute('SELECT * FROM "SongQuests" WHERE "Status" IN (1, 2)').fetchall()
                    for row in rows:
                        _insert_song_record(history, dict(row), preserve_id=True)
                    if rows:
                        history.commit()
                        queue.execute('DELETE FROM "SongQuests" WHERE "Status" IN (1, 2)')
                        queue.commit()
            finally:
                history.close()
                queue.close()
        _storage_split_checked = True

def get_conn() -> sqlite3.Connection:
    _ensure_storage_split()
    conn = getattr(_local, "conn", None)
    if conn is None:
        os.makedirs(DATA_DIR, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        _configure_connection(conn)
        _local.conn = conn
    return conn


def get_history_conn() -> sqlite3.Connection:
    _ensure_storage_split()
    conn = getattr(_history_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(HISTORY_DB_PATH, check_same_thread=False)
        _configure_connection(conn, foreign_keys=False)
        conn.executescript(HISTORY_SCHEMA)
        conn.commit()
        _history_local.conn = conn
    return conn

def close_conn():
    for local in (_local, _history_local):
        conn = getattr(local, "conn", None)
        if conn is not None:
            conn.close()
            local.conn = None

def now_iso() -> str:
    return datetime.now().isoformat(timespec="milliseconds")

SCHEMA = """
CREATE TABLE IF NOT EXISTS "SongQuests" (
    "DbId" INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    "CancelTime" TEXT NULL,
    "CreateTime" TEXT NOT NULL,
    "CustomSortingScore" REAL NOT NULL DEFAULT 0,
    "_CooldownCreateUtc" REAL NULL,
    "_CooldownFinishUtc" REAL NULL,
    "ManualSortOrder" INTEGER NULL,
    "ManualSortGroup" TEXT NULL,
    "EventMsgId" TEXT NULL,
    "FanMedalLevel" INTEGER NOT NULL DEFAULT 0,
    "FanMedalName" TEXT NULL,
    "FinishTime" TEXT NULL,
    "GuardLevel" INTEGER NOT NULL DEFAULT 0,
    "HasFanMedal" INTEGER NOT NULL DEFAULT 0,
    "IsHalted" INTEGER NOT NULL DEFAULT 0,
    "PrimaryIsHalted" INTEGER NOT NULL DEFAULT 0,
    "IsLocked" INTEGER NOT NULL DEFAULT 0,
    "IsManualTop" INTEGER NOT NULL DEFAULT 0,
    "IsMarkedFinished" INTEGER NOT NULL DEFAULT 0,
    "IsSinging" INTEGER NOT NULL DEFAULT 0,
    "IsSuperchat" INTEGER NOT NULL DEFAULT 0,
    "IsManualBottom" INTEGER NOT NULL DEFAULT 0,
    "PreservedCreateTime" TEXT NULL,
    "RelatedPlaylistEntryId" INTEGER NULL,
    "RelatedPlaylistSuggested" INTEGER NOT NULL DEFAULT 0,
    "ReplacedUsernames" TEXT NULL,
    "SongName" TEXT NULL,
    "Status" INTEGER NOT NULL DEFAULT 0,
    "SuperchatPrice" INTEGER NOT NULL DEFAULT 0,
    "UserFace" TEXT NULL,
    "UserId" INTEGER NOT NULL DEFAULT 0,
    "UserIdText" TEXT NULL,
    "UserName" TEXT NULL,
    "UserOpenId" TEXT NULL,
    "UserPlatform" INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY ("RelatedPlaylistEntryId") REFERENCES "PlaylistEntries" ("Id") ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS "PlaylistEntries" (
    "Id" INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    "Artist" TEXT NULL,
    "Comment" TEXT NULL,
    "CreatedAt" TEXT NOT NULL,
    "LastFinishedAt" TEXT NULL,
    "QuestFinishCount" INTEGER NOT NULL DEFAULT 0,
    "SongName" TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS "PlaylistTags" (
    "Type" INTEGER NOT NULL,
    "Value" TEXT NOT NULL,
    PRIMARY KEY ("Type", "Value")
);
CREATE TABLE IF NOT EXISTS "M2M_PlaylistEntryTag" (
    "PlaylistEntryId" INTEGER NOT NULL,
    "PlaylistTagType" INTEGER NOT NULL,
    "PlaylistTagValue" TEXT NOT NULL,
    PRIMARY KEY ("PlaylistEntryId", "PlaylistTagType", "PlaylistTagValue"),
    FOREIGN KEY ("PlaylistEntryId") REFERENCES "PlaylistEntries" ("Id") ON DELETE CASCADE,
    FOREIGN KEY ("PlaylistTagType", "PlaylistTagValue") REFERENCES "PlaylistTags" ("Type", "Value") ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS "BlacklistUsers" (
    "Id" INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    "CreateTime" TEXT NOT NULL,
    "EndTime" TEXT NOT NULL,
    "UserName" TEXT NULL,
    "UserOpenId" TEXT NULL,
    "UserIdText" TEXT NULL,
    "UserPlatform" INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS "JsonSingletons" (
    "Name" TEXT NOT NULL PRIMARY KEY,
    "Value" TEXT NULL
);
CREATE INDEX IF NOT EXISTS "IX_SongQuests_RelatedPlaylistEntryId" ON "SongQuests" ("RelatedPlaylistEntryId");
CREATE INDEX IF NOT EXISTS "IX_SongQuests_Status" ON "SongQuests" ("Status");
CREATE INDEX IF NOT EXISTS "IX_SongQuests_UserOpenId" ON "SongQuests" ("UserOpenId");
CREATE INDEX IF NOT EXISTS "IX_SongQuests_SongName" ON "SongQuests" ("SongName");
CREATE INDEX IF NOT EXISTS "IX_SongQuests_UserCooldown" ON "SongQuests" ("UserOpenId", "IsSuperchat", "CreateTime" DESC) WHERE "Status"!=2;
CREATE INDEX IF NOT EXISTS "IX_SongQuests_SongCooldown" ON "SongQuests" ("SongName" COLLATE NOCASE, "IsSuperchat", "CreateTime" DESC) WHERE "Status"!=2;
CREATE INDEX IF NOT EXISTS "IX_SongQuests_SCEvent" ON "SongQuests" ("EventMsgId") WHERE "IsSuperchat"=1 AND "EventMsgId" IS NOT NULL;
"""

# 历史库只保留点歌记录和索引。关联歌单的 ID 作为历史信息保存，但不建立跨库外键；歌单仍归当前队列库管理。
HISTORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS "SongQuests" (
    "DbId" INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    "CancelTime" TEXT NULL,
    "CreateTime" TEXT NOT NULL,
    "CustomSortingScore" REAL NOT NULL DEFAULT 0,
    "_CooldownCreateUtc" REAL NULL,
    "_CooldownFinishUtc" REAL NULL,
    "ManualSortOrder" INTEGER NULL,
    "ManualSortGroup" TEXT NULL,
    "EventMsgId" TEXT NULL,
    "FanMedalLevel" INTEGER NOT NULL DEFAULT 0,
    "FanMedalName" TEXT NULL,
    "FinishTime" TEXT NULL,
    "GuardLevel" INTEGER NOT NULL DEFAULT 0,
    "HasFanMedal" INTEGER NOT NULL DEFAULT 0,
    "IsHalted" INTEGER NOT NULL DEFAULT 0,
    "PrimaryIsHalted" INTEGER NOT NULL DEFAULT 0,
    "IsLocked" INTEGER NOT NULL DEFAULT 0,
    "IsManualTop" INTEGER NOT NULL DEFAULT 0,
    "IsMarkedFinished" INTEGER NOT NULL DEFAULT 0,
    "IsSinging" INTEGER NOT NULL DEFAULT 0,
    "IsSuperchat" INTEGER NOT NULL DEFAULT 0,
    "IsManualBottom" INTEGER NOT NULL DEFAULT 0,
    "PreservedCreateTime" TEXT NULL,
    "RelatedPlaylistEntryId" INTEGER NULL,
    "RelatedPlaylistSuggested" INTEGER NOT NULL DEFAULT 0,
    "ReplacedUsernames" TEXT NULL,
    "SongName" TEXT NULL,
    "Status" INTEGER NOT NULL DEFAULT 0,
    "SuperchatPrice" INTEGER NOT NULL DEFAULT 0,
    "UserFace" TEXT NULL,
    "UserId" INTEGER NOT NULL DEFAULT 0,
    "UserIdText" TEXT NULL,
    "UserName" TEXT NULL,
    "UserOpenId" TEXT NULL,
    "UserPlatform" INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS "IX_SongQuests_Status" ON "SongQuests" ("Status");
CREATE INDEX IF NOT EXISTS "IX_SongQuests_UserOpenId" ON "SongQuests" ("UserOpenId");
CREATE INDEX IF NOT EXISTS "IX_SongQuests_SongName" ON "SongQuests" ("SongName");
CREATE INDEX IF NOT EXISTS "IX_SongQuests_FinishTime" ON "SongQuests" ("FinishTime");
CREATE INDEX IF NOT EXISTS "IX_SongQuests_UserCooldown" ON "SongQuests" ("UserOpenId", "IsSuperchat", "CreateTime" DESC) WHERE "Status"!=2;
CREATE INDEX IF NOT EXISTS "IX_SongQuests_SongCooldown" ON "SongQuests" ("SongName" COLLATE NOCASE, "IsSuperchat", "CreateTime" DESC) WHERE "Status"!=2;
CREATE INDEX IF NOT EXISTS "IX_SongQuests_SCEvent" ON "SongQuests" ("EventMsgId") WHERE "IsSuperchat"=1 AND "EventMsgId" IS NOT NULL;
"""

_SONG_RECORD_COLUMNS = (
    "DbId", "CancelTime", "CreateTime", "CustomSortingScore", "ManualSortOrder", "ManualSortGroup", "EventMsgId",
    "FanMedalLevel", "FanMedalName", "FinishTime", "GuardLevel", "HasFanMedal",
    "IsHalted", "PrimaryIsHalted", "IsLocked", "IsManualTop", "IsMarkedFinished",
    "IsSinging", "IsSuperchat", "IsManualBottom", "PreservedCreateTime",
    "RelatedPlaylistEntryId", "RelatedPlaylistSuggested", "ReplacedUsernames",
    "SongName", "Status", "SuperchatPrice", "UserFace", "UserId", "UserIdText",
    "UserName", "UserOpenId", "UserPlatform", "_CooldownCreateUtc", "_CooldownFinishUtc",
)


def _insert_song_record(conn, record: dict, preserve_id=False) -> int:
    # 插入一条歌曲记录；保留原 ID 失败时安全改用历史库的新 ID。
    values = dict(record)
    columns = list(_SONG_RECORD_COLUMNS if preserve_id else _SONG_RECORD_COLUMNS[1:])
    placeholders = ", ".join("?" for _ in columns)
    column_sql = ", ".join('"%s"' % column for column in columns)
    try:
        cursor = conn.execute('INSERT INTO "SongQuests" (%s) VALUES (%s)' % (column_sql, placeholders),
                              [values.get(column) for column in columns])
    except sqlite3.IntegrityError:
        if not preserve_id:
            raise
        return _insert_song_record(conn, values, preserve_id=False)
    return int(cursor.lastrowid)


def _find_song_snapshot(conn, snapshot):
    # 按事件身份寻找跨库记录；没有事件 ID 时核对原始内容，避免两个库的自增 ID 碰撞后误删其他歌曲。
    fields = {
        "DbId": "db_id", "EventMsgId": "event_msg_id", "CreateTime": "create_time",
        "SongName": "song_name", "UserOpenId": "user_open_id", "UserName": "user_name",
    }
    values = {key: snapshot.get(key, snapshot.get(alias)) for key, alias in fields.items()}
    event_id = values["EventMsgId"]
    if event_id:
        return conn.execute(
            'SELECT * FROM SongQuests WHERE EventMsgId=? ORDER BY DbId DESC LIMIT 1',
            (event_id,),
        ).fetchone()
    if values["CreateTime"]:
        keys = [key for key, alias in fields.items()
                if key not in ("DbId", "EventMsgId") and (key in snapshot or alias in snapshot)]
        rows = conn.execute(
            'SELECT * FROM SongQuests WHERE ' + ' AND '.join(f'"{key}" IS ?' for key in keys),
            [values[key] for key in keys],
        ).fetchall()
        # 无法唯一确定身份时不猜测目标，保留现有记录供用户再次操作。
        return rows[0] if len(rows) == 1 else None
    # 仅含数字 ID 的请求来自兼容接口；当前管理端会同时发送事件或内容身份。
    return conn.execute('SELECT * FROM SongQuests WHERE DbId=?', (values["DbId"],)).fetchone()


def archive_queue_song(conn, row, status: int, timestamp: str | None = None) -> int:
    # 将一条活动歌曲写入 history.db 后移出 queue.db。
    #
    # 两个 SQLite 文件无法共享一次事务；先持久化历史副本，再删除活动副本，这样意外中断时至多留下可恢复的重复记录，不会丢失点歌记录。
    record = dict(row)
    record["Status"] = int(status)
    if status == SongQuestStatus.Finished:
        record["IsMarkedFinished"] = 1
        record["FinishTime"] = timestamp or now_iso()
        record["_CooldownFinishUtc"] = time.time()
        record["CancelTime"] = None
    elif status == SongQuestStatus.Cancelled:
        record["IsMarkedFinished"] = 0
        record["CancelTime"] = timestamp or now_iso()
        record["FinishTime"] = None
    record["IsSinging"] = 0
    history = get_history_conn()
    history_id = _insert_song_record(history, record, preserve_id=True)
    history.commit()
    conn.execute('DELETE FROM "SongQuests" WHERE "DbId"=?', (record["DbId"],))
    conn.commit()
    log.info("点歌记录归档 source=queue target=history id=%s status=%s event=%s",
             record.get("DbId"), int(status), bool(record.get("EventMsgId")))
    return history_id


def restore_history_song(history_id: int, updates: dict | None = None) -> int | None:
    # 把历史记录恢复为活动队列歌曲，成功后从 history.db 删除原记录。
    history = get_history_conn()
    row = history.execute('SELECT * FROM "SongQuests" WHERE "DbId"=?', (history_id,)).fetchone()
    if row is None:
        return None
    record = dict(row)
    record.update(updates or {})
    record["Status"] = SongQuestStatus.Quested
    record["CancelTime"] = None
    record["FinishTime"] = None
    record["IsMarkedFinished"] = 0
    queue = get_conn()
    queue_id = _insert_song_record(queue, record, preserve_id=True)
    queue.commit()
    history.execute('DELETE FROM "SongQuests" WHERE "DbId"=?', (history_id,))
    history.commit()
    log.info("点歌记录恢复 source=history target=queue history_id=%s queue_id=%s",
             history_id, queue_id)
    return queue_id


def restore_deleted_song_records(snapshots, *, replace_transformed=False) -> dict:
    # 恢复数据页删除/状态变更前的记录快照。
    #
    # 快照只保存在 GUI 进程内的撤销栈，退出程序即失效。``replace_transformed``仅用于“完成/取消/恢复队列”这类跨库状态变更：先移除当前变体，再把原记录写回原库；批量永久删除的撤销则只需原样插回。
    queue = get_conn()
    history = get_history_conn()
    restored = skipped = 0
    related_playlist_ids = set()
    for snapshot in snapshots or []:
        if not isinstance(snapshot, dict):
            skipped += 1
            continue
        scope = snapshot.get("scope")
        record = snapshot.get("record")
        if scope not in ("queue", "history") or not isinstance(record, dict) or not record.get("CreateTime"):
            skipped += 1
            continue
        target = queue if scope == "queue" else history
        if record.get("RelatedPlaylistEntryId"):
            related_playlist_ids.add(record["RelatedPlaylistEntryId"])
        existing = target.execute('SELECT 1 FROM "SongQuests" WHERE "DbId"=?',
                                  (record.get("DbId"),)).fetchone()
        if existing is not None:
            skipped += 1
            continue
        if replace_transformed:
            other = history if scope == "queue" else queue
            current = _find_song_snapshot(other, record)
            if current is not None:
                other.execute('DELETE FROM "SongQuests" WHERE "DbId"=?', (current["DbId"],))
        _insert_song_record(target, record, preserve_id=True)
        restored += 1
    history.commit()
    for playlist_id in related_playlist_ids:
        stats = history.execute(
            'SELECT COUNT(*) AS "Count", MAX("FinishTime") AS "Latest" FROM "SongQuests" '
            'WHERE "RelatedPlaylistEntryId"=? AND "Status"=1',
            (playlist_id,),
        ).fetchone()
        queue.execute('UPDATE "PlaylistEntries" SET "QuestFinishCount"=?, "LastFinishedAt"=? WHERE "Id"=?',
                      (stats["Count"], stats["Latest"], playlist_id))
    queue.commit()
    log.info("数据页撤销恢复 records=%d skipped=%d replace_transformed=%s",
             restored, skipped, bool(replace_transformed))
    return {"restored": restored, "skipped": skipped}

def init_db():
    conn = get_conn()
    log.info("初始化数据库 queue=%s history=%s", QUEUE_DB_PATH, HISTORY_DB_PATH)
    conn.executescript(SCHEMA)
    # 新库使用 StageConfig；从旧数据复制而来时，仅在新键尚不存在的情况下写入当前应用标识后移除弃用键，避免数据库保留重复标识。
    try:
        old_config = conn.execute(
            "SELECT Value FROM JsonSingletons WHERE Name=?", (_LEGACY_CONFIG_STORE_NAME,)
        ).fetchone()
        new_config = conn.execute(
            "SELECT 1 FROM JsonSingletons WHERE Name=?", (_CONFIG_STORE_NAME,)
        ).fetchone()
        if old_config is not None and new_config is None:
            conn.execute("INSERT INTO JsonSingletons(Name, Value) VALUES(?, ?)",
                         (_CONFIG_STORE_NAME, old_config["Value"]))
        if old_config is not None:
            conn.execute("DELETE FROM JsonSingletons WHERE Name=?", (_LEGACY_CONFIG_STORE_NAME,))
    except sqlite3.OperationalError:
        pass
    # 为已有数据库补充缺失列，避免读取时缺少字段。
    try:
        conn.execute('ALTER TABLE "BlacklistUsers" ADD COLUMN "UserIdText" TEXT NULL')
    except sqlite3.OperationalError:
        pass  # 列已存在
    try:
        conn.execute('ALTER TABLE "SongQuests" ADD COLUMN "IsManualBottom" INTEGER NOT NULL DEFAULT 0')
    except sqlite3.OperationalError:
        pass  # 列已存在
    # 手动顺序不再复用自动排序分。队列与历史库都保留该字段，保证撤销、完成/取消归档、恢复历史后不会丢失当时所在分组的人工顺序。
    history = get_history_conn()
    for target in (conn, history):
        for column_sql in (
            'ALTER TABLE "SongQuests" ADD COLUMN "_CooldownCreateUtc" REAL NULL',
            'ALTER TABLE "SongQuests" ADD COLUMN "_CooldownFinishUtc" REAL NULL',
            'ALTER TABLE "SongQuests" ADD COLUMN "ManualSortOrder" INTEGER NULL',
            'ALTER TABLE "SongQuests" ADD COLUMN "ManualSortGroup" TEXT NULL',
        ):
            try:
                target.execute(column_sql)
            except sqlite3.OperationalError:
                pass  # 列已存在
    try:
        # IsHalted 是歌曲的聚合暂离态；主点歌人的个人暂离态单独保存，避免同歌多人暂离时其中一人回来会误将整首歌恢复。
        conn.execute('ALTER TABLE "SongQuests" ADD COLUMN "PrimaryIsHalted" INTEGER NOT NULL DEFAULT 0')
        conn.execute('UPDATE "SongQuests" SET "PrimaryIsHalted"="IsHalted"')
    except sqlite3.OperationalError:
        pass  # 列已存在
    for idx_sql in (
        'CREATE UNIQUE INDEX IF NOT EXISTS "IX_PlaylistEntries_SongName_Artist" ON "PlaylistEntries" ("SongName", "Artist")',
        'CREATE UNIQUE INDEX IF NOT EXISTS "IX_BlacklistUsers_Platform_OpenId" ON "BlacklistUsers" ("UserPlatform", "UserOpenId")',
    ):
        try:
            conn.execute(idx_sql)
        except (sqlite3.OperationalError, sqlite3.IntegrityError):
            logging.getLogger("db").warning("唯一索引创建失败（可能存在重复数据）: %s", idx_sql)
    conn.commit()
    history.commit()


_HISTORY_IMPORT_COLUMNS = (
    "CancelTime", "CreateTime", "CustomSortingScore", "ManualSortOrder", "ManualSortGroup", "EventMsgId",
    "FanMedalLevel", "FanMedalName", "FinishTime", "GuardLevel",
    "HasFanMedal", "IsHalted", "PrimaryIsHalted", "IsLocked",
    "IsManualTop", "IsMarkedFinished", "IsSinging", "IsSuperchat",
    "IsManualBottom", "PreservedCreateTime", "RelatedPlaylistSuggested",
    "ReplacedUsernames", "SongName", "Status", "SuperchatPrice",
    "UserFace", "UserId", "UserIdText", "UserName", "UserOpenId",
    "UserPlatform",
)


def import_legacy_history() -> dict:
    # 导入旧数据根的历史记录，但绝不导入仍在队列中的歌曲。
    #
    # 导入条件严格限制为 ``Status in (1, 2)``；旧队列、置顶、置底、暂离和当前演唱状态均不会进入新数据库。以事件 ID 为主、以时间/歌曲/用户/状态为后备的去重规则让按钮可安全重复点击。
    source_path = legacy_db_path()
    if not os.path.isfile(source_path):
        return {"imported": 0, "skipped": 0, "reason": "legacy-missing"}
    if os.path.abspath(source_path) in {
            os.path.abspath(DB_PATH), os.path.abspath(HISTORY_DB_PATH), os.path.abspath(_STAGE_DB_PATH)}:
        return {"imported": 0, "skipped": 0, "reason": "same-path"}

    source = None
    try:
        source = sqlite3.connect(source_path)
        source.row_factory = sqlite3.Row
        has_table = source.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='SongQuests'"
        ).fetchone()
        if has_table is None:
            return {"imported": 0, "skipped": 0, "reason": "history-missing"}
        source_columns = {row["name"] for row in source.execute('PRAGMA table_info("SongQuests")')}
        if not {"CreateTime", "SongName", "Status"}.issubset(source_columns):
            return {"imported": 0, "skipped": 0, "reason": "invalid-history"}
        columns = tuple(column for column in _HISTORY_IMPORT_COLUMNS if column in source_columns)
        rows = source.execute(
            'SELECT %s FROM "SongQuests" WHERE "Status" IN (1, 2) ORDER BY "DbId"' %
            ", ".join('"%s"' % column for column in columns)
        ).fetchall()
    except sqlite3.Error as exc:
        raise RuntimeError("无法读取旧历史记录：%s" % exc) from exc
    finally:
        if source is not None:
            source.close()

    conn = get_history_conn()
    existing_event_ids = {
        str(row[0]) for row in conn.execute(
            'SELECT "EventMsgId" FROM "SongQuests" WHERE "EventMsgId" IS NOT NULL AND "EventMsgId" != ""'
        )
    }

    def fingerprint(row):
        return tuple(str(row.get(key) or "") for key in
                     ("CreateTime", "SongName", "UserOpenId", "Status", "FinishTime", "CancelTime"))

    current_rows = conn.execute(
        'SELECT "CreateTime", "SongName", "UserOpenId", "Status", "FinishTime", "CancelTime", "EventMsgId" FROM "SongQuests"'
    ).fetchall()
    existing_fingerprints = {fingerprint(dict(row)) for row in current_rows}
    placeholders = ", ".join("?" for _ in columns)
    column_sql = ", ".join('"%s"' % column for column in columns)
    imported = skipped = 0
    for row in rows:
        value = dict(row)
        event_id = str(value.get("EventMsgId") or "")
        key = fingerprint(value)
        # 可靠事件 ID 只与事件 ID 比较；内容指纹仅兼容缺失事件 ID 的导入记录。
        if ((event_id and event_id in existing_event_ids)
                or (not event_id and key in existing_fingerprints)):
            skipped += 1
            continue
        conn.execute('INSERT INTO "SongQuests" (%s) VALUES (%s)' % (column_sql, placeholders),
                     [value.get(column) for column in columns])
        if event_id:
            existing_event_ids.add(event_id)
        existing_fingerprints.add(key)
        imported += 1
    conn.commit()
    return {"imported": imported, "skipped": skipped, "reason": "ok"}

# ---- 行转 dict 工具 ----
def row_to_dict(row) -> dict:
    d = dict(row)
    for k in list(d.keys()):
        if d[k] is None:
            continue
        if isinstance(d[k], int) and k in ("IsLocked", "IsSinging", "IsHalted", "HasFanMedal",
                                           "IsManualTop", "IsMarkedFinished", "IsSuperchat",
                                           "RelatedPlaylistSuggested"):
            d[k] = bool(d[k])
    return d

def parse_json_list(s):
    if not s:
        return []
    try:
        v = json.loads(s)
        return v if isinstance(v, list) else []
    except Exception:
        return []

def dump_json_list(lst):
    return json.dumps(lst, ensure_ascii=False) if lst else None
