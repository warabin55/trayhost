"""Bounded UTF-8 application and child-process logs."""
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import threading

_lock = threading.RLock()


class LogWriter:
    def __init__(self, logger, level):
        self.logger, self.level = logger, level
    def write(self, text):
        if text.strip():
            self.logger.log(self.level, text.rstrip())
        return len(text)
    def flush(self):
        pass


def _needs_log_writer(stream):
    """出力先がない、書けない、または NUL に捨てられる場合だけ差し替える。"""
    if stream is None:
        return True
    try:
        if stream.closed:
            return True
    except AttributeError:
        pass
    try:
        if hasattr(stream, "writable") and not stream.writable():
            return True
        if not callable(getattr(stream, "write", None)):
            return True
        try:
            fd = stream.fileno()
        except (AttributeError, OSError, ValueError):
            # StringIO・capture・LogWriter は fd がなくても出力を受け取れる。
            # 空文字で内容を増やさず、書き込み可能かを確認する。
            stream.write("")
            return False
        os.fstat(fd)
    except (OSError, ValueError, TypeError):
        # 閉鎖済み fd や書き込み不能が確認できた場合はログへ救済する。
        return True
    try:
        from .win32 import is_null_device
        return is_null_device(fd)
    except Exception:
        # デバイス判定だけが失敗した場合は意図的なリダイレクトを奪わない。
        return False


def setup(app_id, log_dir, level=logging.INFO):
    from .config import validate_id
    validate_id(app_id)
    path = Path(log_dir).resolve() / f"{app_id}.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    with _lock:
        if not any(getattr(h, "_trayhost_path", None) == str(path) for h in root.handlers):
            handler = RotatingFileHandler(path, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8")
            handler._trayhost_path = str(path)
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s"))
            root.addHandler(handler)
        root.setLevel(level)
        logger = logging.getLogger(app_id)
        sys.excepthook = lambda typ, value, tb: logger.critical("未処理の例外", exc_info=(typ, value, tb))
        threading.excepthook = lambda args: logger.critical(
            "スレッドの未処理例外", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        if _needs_log_writer(sys.stdout):
            sys.stdout = LogWriter(logger, logging.INFO)
        if _needs_log_writer(sys.stderr):
            sys.stderr = LogWriter(logger, logging.ERROR)
    return logger


class RotatingFileWriter:
    def __init__(self, path, max_bytes=5 * 1024 * 1024, backups=1):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.handler = RotatingFileHandler(path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8")
        self.handler.setFormatter(logging.Formatter("%(message)s"))
        self.pending = ""
        self.lock = threading.RLock()

    def _line(self, line):
        record = logging.LogRecord("child", logging.INFO, "", 0, line.rstrip("\r"), (), None)
        # RotatingFileHandler counts characters; child logs promise byte limits.
        stream = self.handler.stream
        if stream is not None and self.handler.maxBytes > 0:
            stream.seek(0, 2)
            size = len((record.getMessage() + self.handler.terminator).encode("utf-8"))
            if stream.tell() and stream.tell() + size >= self.handler.maxBytes:
                self.handler.doRollover()
        self.handler.emit(record)

    def write(self, text):
        with self.lock:
            self.pending += text
            while "\n" in self.pending:
                line, self.pending = self.pending.split("\n", 1)
                self._line(line)
            # Bound memory even for children emitting an endless unterminated line.
            while len(self.pending) >= 65536:
                self._line(self.pending[:65536])
                self.pending = self.pending[65536:]
        return len(text)

    def flush(self):
        with self.lock:
            if self.pending:
                self._line(self.pending)
                self.pending = ""
            self.handler.flush()

    def close(self):
        self.flush()
        self.handler.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
