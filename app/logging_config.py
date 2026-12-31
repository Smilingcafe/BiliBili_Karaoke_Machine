# 运行日志配置：按日期/容量轮转、隐私脱敏与统一上下文格式。
from __future__ import annotations

import logging
import os
import re
import time
from datetime import datetime


LOG_RETENTION_DAYS = 180
LOG_TOTAL_LIMIT_BYTES = 100 * 1024 * 1024
LOG_FILE_LIMIT_BYTES = 10 * 1024 * 1024


_REDACTION_PATTERNS = (
        re.compile(r"(?i)(SESSDATA|bili_jct|DedeUserID__ckMd5|bili_ticket|access[_-]?token|authorization|openlive_access_key_id|openlive_access_key_secret|access_key_secret|room_code)"
                   r"([\s\"']*[:=][\s\"']*)([^\s,;&\"']+)"),
        re.compile(r"(?i)(cookie)([\s\"']*[:=][\s\"']*)([^\r\n]+)"),
)
_IDENTITY_CODE_LOG = re.compile(r"(启动互动 |开放平台连接异常 |开放平台连接失败 )([^\s:：]+)")


def redact_log_text(text, sensitive_values=()):
    # 共享日志与诊断导出的脱敏规则，并覆盖历史日志中的裸身份码。
    for value in sorted({str(value) for value in sensitive_values if value}, key=len, reverse=True):
        text = text.replace(value, "***")
    for pattern in _REDACTION_PATTERNS:
        text = pattern.sub(r"\1\2***", text)
    return _IDENTITY_CODE_LOG.sub(r"\1***", text)


class _RedactingFormatter(logging.Formatter):
    # 日志用于定位问题，但绝不应把 Cookie、令牌或授权头写进磁盘。

    def format(self, record):
        return redact_log_text(super().format(record))


class RetentionFileHandler(logging.FileHandler):
    # 单进程日志文件：保留 180 天，且所有归档合计不超过 100 MiB。

    def __init__(self, filename, *, retention_days=LOG_RETENTION_DAYS,
                 total_limit_bytes=LOG_TOTAL_LIMIT_BYTES,
                 file_limit_bytes=LOG_FILE_LIMIT_BYTES, **kwargs):
        self.retention_days = int(retention_days)
        self.total_limit_bytes = int(total_limit_bytes)
        self.file_limit_bytes = int(file_limit_bytes)
        self._opened_day = datetime.now().date()
        directory = os.path.dirname(os.path.abspath(os.fspath(filename)))
        if directory:
            os.makedirs(directory, exist_ok=True)
        super().__init__(filename, **kwargs)
        self._prune()

    def _archive_path(self):
        return "%s.%s" % (self.baseFilename, datetime.now().strftime("%Y%m%d-%H%M%S-%f"))

    def _rotate(self):
        if self.stream is not None:
            self.stream.flush()
            self.stream.close()
            self.stream = None
        if os.path.isfile(self.baseFilename) and os.path.getsize(self.baseFilename):
            os.replace(self.baseFilename, self._archive_path())
        self.stream = self._open()
        self._opened_day = datetime.now().date()
        # 容量策略在轮转点立即执行，避免短时间内遗留归档超过总上限。
        self._prune()

    def _prune(self):
        folder = os.path.dirname(self.baseFilename)
        base = os.path.basename(self.baseFilename)
        try:
            entries = [
                os.path.join(folder, name) for name in os.listdir(folder)
                if name == base or name.startswith(base + ".")
            ]
        except OSError:
            return
        cutoff = time.time() - self.retention_days * 24 * 60 * 60
        archived = []
        for path in entries:
            try:
                if path != self.baseFilename and os.path.getmtime(path) < cutoff:
                    os.remove(path)
                    continue
                archived.append(path)
            except OSError:
                continue
        total = sum(os.path.getsize(path) for path in archived if os.path.isfile(path))
        # 仅删除已归档文件；正在写入的当前日志永远不在这里删除。
        for path in sorted((p for p in archived if p != self.baseFilename), key=os.path.getmtime):
            if total <= self.total_limit_bytes:
                break
            try:
                size = os.path.getsize(path)
                os.remove(path)
                total -= size
            except OSError:
                continue

    def emit(self, record):
        try:
            now = datetime.now().date()
            if now != self._opened_day or (
                    os.path.isfile(self.baseFilename)
                    and os.path.getsize(self.baseFilename) >= self.file_limit_bytes):
                self._rotate()
            super().emit(record)
            # 当前日志也纳入 100 MiB 预算，因此每次实际写入后立即维护归档。
            # 成功轮询和舞台帧不会记录 INFO 日志，目录通常只有少量 10 MiB 分卷，这里的目录扫描不会落在渲染热路径上。
            self._prune()
        except Exception:
            self.handleError(record)


def configure_logging(log_dir: str) -> logging.Logger:
    # 配置根日志器；重复调用不会叠加 Handler。
    os.makedirs(log_dir, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    formatter = _RedactingFormatter(
        "%(asctime)s.%(msecs)03d [%(levelname)s] [%(process)d/%(threadName)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    file_handler = RetentionFileHandler(os.path.join(log_dir, "stage.log"), encoding="utf-8")
    file_handler.setFormatter(formatter)
    root.addHandler(console)
    root.addHandler(file_handler)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    root.info("日志系统已启动：保留期=%d 天，总容量上限=%d MiB，单文件轮转=%d MiB",
              LOG_RETENTION_DAYS, LOG_TOTAL_LIMIT_BYTES // 1024 // 1024,
              LOG_FILE_LIMIT_BYTES // 1024 // 1024)
    return root
