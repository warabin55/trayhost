"""PID identity records. Never fall back to command-line matching."""
from dataclasses import dataclass, asdict
from pathlib import Path
import json
import math
import os
import tempfile
import psutil
from .config import validate_id


@dataclass(frozen=True)
class PidRecord:
    pid: int
    create_time: float
    exe: str
    argv: list[str]
    app_id: str


def write(path, app_id=None):
    path = Path(path)
    app_id = validate_id(app_id if app_id is not None else path.stem)
    proc = psutil.Process()
    record = PidRecord(proc.pid, proc.create_time(), proc.exe(), proc.cmdline(), app_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(asdict(record), stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read(path) -> PidRecord | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        record = PidRecord(**data)
        validate_id(record.app_id)
        if (type(record.pid) is not int or record.pid <= 0
                or type(record.create_time) not in (int, float)
                or not math.isfinite(record.create_time) or record.create_time <= 0
                or not isinstance(record.exe, str) or not record.exe
                or not isinstance(record.argv, list)
                or any(not isinstance(x, str) for x in record.argv)):
            return None
        return record
    except (OSError, ValueError, TypeError):
        return None


def find_live(path):
    record = read(path)
    if record is None:
        return None
    try:
        proc = psutil.Process(record.pid)
        if abs(proc.create_time() - record.create_time) <= 1 and proc.is_running():
            return proc
    except psutil.Error:
        pass
    return None


def remove_if_own(path):
    record = read(path)
    if record and record.pid == os.getpid():
        if abs(record.create_time - psutil.Process().create_time()) <= 1:
            Path(path).unlink(missing_ok=True)
