import io
import json
import os
import re
import sqlite3
import stat
import tempfile
import zipfile
from contextlib import closing

from . import db
from .logging_config import redact_log_text

_TABLES = ("PlaylistEntries", "PlaylistTags", "M2M_PlaylistEntryTag", "BlacklistUsers", "SongQuests")
_LOG_NAME = re.compile(r"stage\.log(?:\.\d{8}-\d{6}-\d{6})?\Z")
_SECRET_KEY = re.compile(r"(?i)(cookie|secret|token|authorization|sessdata|bili_jct|access_key|room_code)")


def _secret_values(value):
    if not isinstance(value, dict):
        return []
    values = []
    for key, item in value.items():
        if isinstance(item, dict):
            values.extend(_secret_values(item))
        elif _SECRET_KEY.search(str(key)) and isinstance(item, str) and item:
            values.append(item)
    return values


def _clean_value(value, sensitive):
    if isinstance(value, str):
        return redact_log_text(value, sensitive)
    if isinstance(value, list):
        return [_clean_value(item, sensitive) for item in value]
    if isinstance(value, dict):
        return {key: _clean_value(item, sensitive) for key, item in value.items()
                if not _SECRET_KEY.search(str(key))}
    return value


def build_diagnostic_archive(db_path, log_dir):
    # 只在内存保存完整快照，按已知表和公开设置重建磁盘副本，避免空闲页或旧键夹带凭据。
    output = io.BytesIO()
    sensitive = []
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        if os.path.isfile(db_path):
            with closing(sqlite3.connect(db_path)) as source, closing(sqlite3.connect(":memory:")) as snapshot:
                source.backup(snapshot)
                snapshot.row_factory = sqlite3.Row
                settings = {}
                for row in snapshot.execute("SELECT Name, Value FROM JsonSingletons"):
                    try:
                        value = json.loads(row["Value"])
                    except (ValueError, TypeError):
                        continue
                    sensitive.extend(_secret_values(value))
                    if row["Name"] == "StageConfig" and isinstance(value, dict):
                        settings = {key: item for key, item in value.items()
                                    if key.startswith(("style_", "board_notice_", "pred_")) or key == "board_title"}
                with tempfile.TemporaryDirectory(prefix="stage-diagnostic-") as folder:
                    target = os.path.join(folder, "Stage.db")
                    with closing(sqlite3.connect(target)) as clean:
                        clean.executescript(db.SCHEMA)
                        for table in _TABLES:
                            available = {row["name"] for row in snapshot.execute('PRAGMA table_info("' + table + '")')}
                            columns = [row[1] for row in clean.execute('PRAGMA table_info("' + table + '")') if row[1] in available]
                            if not columns:
                                continue
                            fields = ",".join('"' + column + '"' for column in columns)
                            records = snapshot.execute('SELECT ' + fields + ' FROM "' + table + '"')
                            clean.executemany('INSERT INTO "' + table + '" (' + fields + ') VALUES ('
                                              + ','.join('?' for _ in columns) + ')',
                                              (tuple(_clean_value(value, sensitive) for value in row) for row in records))
                        clean.execute("INSERT INTO JsonSingletons(Name,Value) VALUES('StageConfig',?)",
                                      (json.dumps(_clean_value(settings, sensitive), ensure_ascii=False),))
                        clean.commit()
                    archive.write(target, "Stage.db")
        if os.path.isdir(log_dir):
            with os.scandir(log_dir) as entries:
                for entry in entries:
                    if not _LOG_NAME.fullmatch(entry.name) or not entry.is_file(follow_symlinks=False):
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
                        continue
                    # 只归档自身 UTF-8 文本日志，不把副本、链接或解码失败的原始字节作为回退。
                    with open(entry.path, encoding="utf-8-sig") as stream:
                        text = stream.read()
                    archive.writestr("logs/" + entry.name, redact_log_text(text, sensitive).encode("utf-8"))
    output.seek(0)
    return output
