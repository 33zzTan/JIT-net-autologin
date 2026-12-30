"""日志模块：同时输出到控制台和 logs/ 目录下的日志文件。

* 一次性登录写 ``logs/autologin.log``
* 常驻保活写 ``logs/keepalive.log``（它 7×24 跑，必须按天轮转，否则会一直变大）
* 可配 ``log.clear_every_days``：每 N 天把 logs 目录里的日志整体清空一次

轮转是自己写的（约 40 行）：Windows 上两个进程同时持有一个日志文件时，
标准库的 ``TimedRotatingFileHandler`` 在重命名那一步会失败刷错误。
现在两个进程各写各的文件，谁也不会抢。
"""
from __future__ import annotations

import logging
import os
import sys
import time

from .paths import LOG_DIR

_LOGGER_NAME = "jitauth"

# 「每 N 天整体清空一次」的记账文件：放在日志目录里，进程重启后接着算剩余天数
_CLEAR_MARKER = ".last_clear"


def _marker_path(folder: str) -> str:
    return os.path.join(folder, _CLEAR_MARKER)


def _read_last_clear(folder: str) -> float:
    """上次清空的时间戳；没有记账文件时返回 0（表示还没开始计时）。"""
    try:
        with open(_marker_path(folder), "r", encoding="utf-8") as fh:
            return float(fh.read().strip() or 0)
    except (OSError, ValueError):
        return 0.0


def _write_last_clear(folder: str, when: float) -> None:
    try:
        os.makedirs(folder, exist_ok=True)
        tmp = _marker_path(folder) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write("%.0f" % when)
        os.replace(tmp, _marker_path(folder))
    except OSError:
        pass


def _is_log_file(name: str) -> bool:
    """keepalive.log / keepalive.log.2026-12-05 / autologin.log 都算日志。"""
    return name.endswith(".log") or ".log." in name


def _purge_old_logs(keep_days: int) -> None:
    if keep_days <= 0 or not os.path.isdir(LOG_DIR):
        return
    cutoff = time.time() - keep_days * 86400
    for name in os.listdir(LOG_DIR):
        # logs/ 里除了 *.log，还有病历 jsonl、guard.json、状态 json 等业务数据；
        # 这里只能清理轮转日志，不能按“整个目录超期”统统删掉。
        if not _is_log_file(name):
            continue
        path = os.path.join(LOG_DIR, name)
        try:
            if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                os.remove(path)
        except OSError:
            pass


def _force_utf8_console() -> None:
    """避免计划任务/重定向时中文日志变成乱码。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


class DailyFileHandler(logging.Handler):
    """按天轮转的文件日志（跨午夜自动切到 ``<name>.YYYY-MM-DD``）。

    ``clear_every_days > 0`` 时，从上次清空算起满 N 天就把整个 logs 目录里的
    日志删一遍（含按天轮转出来的旧文件），然后重新开始写。
    """

    def __init__(self, path: str, keep_days: int = 14, encoding: str = "utf-8",
                 clear_every_days: float = 0.0) -> None:
        super().__init__()
        self.path = path
        self.keep_days = keep_days
        self.encoding = encoding
        self.clear_every_days = float(clear_every_days or 0)
        self._stream = None
        self._day = None
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._open(time.localtime())
        folder = os.path.dirname(path)
        self._last_clear = _read_last_clear(folder)
        if self.clear_every_days > 0 and self._last_clear <= 0:
            # 第一次启用（还没有记账文件）：只开始计时，不立刻把现存日志抹掉
            self._last_clear = time.time()
            _write_last_clear(folder, self._last_clear)

    def _open(self, tm: time.struct_time) -> None:
        self._day = (tm.tm_year, tm.tm_mon, tm.tm_mday)
        self._stream = open(self.path, "a", encoding=self.encoding, errors="replace")

    def emit(self, record: logging.LogRecord) -> None:
        try:
            tm = time.localtime(record.created)
            if (tm.tm_year, tm.tm_mon, tm.tm_mday) != self._day:
                self._rotate(tm)
            if self._clear_due(record.created):
                self._clear_all(record.created)
            if self._stream is None:
                self._open(tm)
            self._stream.write(self.format(record) + "\n")
            self._stream.flush()
        except Exception:  # noqa: BLE001 - 日志写失败不能影响主流程
            self.handleError(record)

    def _rotate(self, tm: time.struct_time) -> None:
        try:
            if self._stream is not None:
                self._stream.close()
        except OSError:
            pass
        self._stream = None
        stamp = "%04d-%02d-%02d" % self._day
        try:
            os.replace(self.path, f"{self.path}.{stamp}")
        except OSError:
            pass
        self._open(tm)
        self._purge()

    def _purge(self) -> None:
        if self.keep_days <= 0:
            return
        base = os.path.basename(self.path) + "."
        cutoff = time.time() - self.keep_days * 86400
        folder = os.path.dirname(self.path)
        try:
            for name in os.listdir(folder):
                if not name.startswith(base):
                    continue
                full = os.path.join(folder, name)
                try:
                    if os.path.isfile(full) and os.path.getmtime(full) < cutoff:
                        os.remove(full)
                except OSError:
                    pass
        except OSError:
            pass

    # -- 每 N 天整体清空 ---------------------------------------------------- #
    def _clear_due(self, now: float) -> bool:
        if self.clear_every_days <= 0:
            return False
        return (now - self._last_clear) >= self.clear_every_days * 86400

    def _clear_all(self, now: float) -> None:
        """把 logs 目录里的日志全部删掉（含按天轮转出来的旧文件）。

        顺序必须是「先关自己的句柄 → 再删 → 再重新打开」：
        Windows 上别人打开着的文件删不掉；而直接以写模式截断一个还开着的
        日志文件，会让原句柄继续按老偏移往下写，前面留下一段 NUL 空洞。
        """
        try:
            if self._stream is not None:
                self._stream.close()
        except OSError:
            pass
        self._stream = None
        folder = os.path.dirname(self.path)
        try:
            for name in os.listdir(folder):
                if not _is_log_file(name):
                    continue
                try:
                    os.remove(os.path.join(folder, name))
                except OSError:
                    pass  # 另一个进程正开着它，下次清空再删
        except OSError:
            pass
        self._open(time.localtime(now))
        self._last_clear = now
        _write_last_clear(folder, now)

    def close(self) -> None:
        try:
            if self._stream is not None:
                self._stream.close()
        except OSError:
            pass
        self._stream = None
        super().close()


def get_logger(quiet: bool = False, keep_days: int = 14,
               filename: str = "autologin.log",
               clear_every_days: float = 0.0) -> logging.Logger:
    """取日志器。

    ``filename`` 不同时会自动换文件（同一个进程里一般只用一个）。
    ``clear_every_days > 0`` 时每 N 天把 logs 目录整体清空一次。
    """
    logger = logging.getLogger(_LOGGER_NAME)
    current = getattr(logger, "_jit_file", None)
    if logger.handlers and current == filename:
        return logger
    if logger.handlers and current != filename:
        for handler in list(logger.handlers):
            try:
                handler.close()
            except Exception:  # noqa: BLE001
                pass
            logger.removeHandler(handler)

    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    _force_utf8_console()
    logger._jit_file = filename  # type: ignore[attr-defined]

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    try:
        _purge_old_logs(keep_days)
        handler = DailyFileHandler(os.path.join(LOG_DIR, filename),
                                   keep_days=max(1, keep_days),
                                   clear_every_days=clear_every_days)
        handler.setLevel(logging.DEBUG)
        handler.setFormatter(fmt)
        logger.addHandler(handler)
    except OSError:
        pass  # 日志目录不可写时仍然继续运行

    if sys.stdout is not None and not quiet:
        sh = logging.StreamHandler(sys.stdout)
        sh.setLevel(logging.INFO)
        sh.setFormatter(fmt)
        logger.addHandler(sh)

    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    return logger
