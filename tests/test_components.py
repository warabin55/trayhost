from unittest.mock import Mock
import ctypes
import io
import json
import logging
import os
import subprocess
import sys
import threading
import uuid
import pytest
from trayhost import pidfile, win32, logs
from trayhost.workers import ThreadWorker, WorkerContext, Backoff

# 自然終了するログ回帰テストだけで、実際の起動関数を使用する。
_real_run = subprocess.run
_real_popen = subprocess.Popen


def test_real_pid_identity(tmp_path):
    path = tmp_path / "example.pid"
    pidfile.write(path)
    record = pidfile.read(path)
    assert record.pid == os.getpid()
    assert record.app_id == "example"
    assert pidfile.find_live(path).pid == os.getpid()
    assert not list(tmp_path.glob("*.tmp"))
    pidfile.remove_if_own(path)
    assert not path.exists()


@pytest.mark.parametrize("value", ["{}", "null", "garbage", '{"pid": 0}'])
def test_bad_pid_records(tmp_path, value):
    path = tmp_path / "bad.pid"
    path.write_text(value)
    assert pidfile.read(path) is None
    assert pidfile.find_live(path) is None


def test_real_mutex_event():
    app_id = "test-" + uuid.uuid4().hex
    with win32.SingleInstance(app_id):
        with pytest.raises(win32.AlreadyRunning):
            win32.SingleInstance(app_id)
    with win32.SingleInstance(app_id):
        pass
    assert not win32.signal_stop(app_id)
    called = threading.Event()
    with win32.StopEvent(app_id) as event:
        thread = event.wait_thread(called.set)
        assert win32.signal_stop(app_id)
        assert called.wait(2)
        thread.join(2)
    assert not win32.signal_stop(app_id)
    with win32.StopEvent(app_id) as event:
        assert win32.kernel32.WaitForSingleObject(event.handle, 0) == 258


def test_null_mutex(monkeypatch):
    monkeypatch.setattr(win32.kernel32, "CreateMutexW", lambda *a: 0)
    with pytest.raises(OSError):
        win32.SingleInstance("test")


def test_job_order_and_failure(monkeypatch):
    order = []
    monkeypatch.setattr(win32.kernel32, "CreateJobObjectW", lambda *a: 123)
    monkeypatch.setattr(win32.kernel32, "SetInformationJobObject", lambda *a: 1)
    monkeypatch.setattr(win32.kernel32, "CloseHandle", lambda *a: order.append("close") or 1)
    monkeypatch.setattr(win32.kernel32, "AssignProcessToJobObject", lambda *a: order.append("assign") or 1)
    monkeypatch.setattr(win32.ntdll, "NtResumeProcess", lambda *a: order.append("resume") or 0)
    child = Mock(_handle=456)
    def spawn(args, **kwargs):
        assert kwargs["creationflags"] & 4
        assert kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
        order.append("spawn")
        return child
    monkeypatch.setattr(subprocess, "Popen", spawn)
    with win32.JobObject() as job:
        assert job.spawn(["python"]) is child
    assert order == ["spawn", "assign", "resume", "close"]
    monkeypatch.setattr(win32.kernel32, "AssignProcessToJobObject", lambda *a: 0)
    with win32.JobObject() as job, pytest.raises(OSError):
        job.spawn(["python"])
    child.terminate.assert_called_once()
    child.wait.assert_called_once()


def test_backoff_reset():
    backoff = Backoff()
    assert [backoff.next(1) for _ in range(5)] == [5, 10, 30, 60, 60]
    assert backoff.next(60) == 5
    assert backoff.next(1) == 10


def test_threadworker_error_and_stop(monkeypatch):
    ctx = Mock(spec=WorkerContext)
    worker = ThreadWorker(Mock(side_effect=ValueError("failure")))
    worker.ctx = ctx
    worker.stopping = Mock()
    worker.stopping.is_set.return_value = False
    worker.stopping.wait.side_effect = [False, True]
    worker._run()
    assert worker.target.call_count == 2
    assert [call.args[0] for call in worker.stopping.wait.call_args_list] == [5, 10]
    ctx.set_state.assert_called_with("error", "failure")
    running = threading.Event()
    def target(stop, ctx):
        assert not threading.current_thread().daemon
        running.set()
        stop.wait()
    worker = ThreadWorker(target)
    worker.start()
    assert running.wait(2)
    worker.stop()
    worker.join(2)
    assert not worker.is_alive()


def test_rotating_writer(tmp_path):
    path = tmp_path / "child.log"
    with logs.RotatingFileWriter(path, max_bytes=40) as writer:
        writer.write("partial")
        assert path.read_text() == ""
        writer.write(" line\n")
        for _ in range(20):
            writer.write("日本語ログ\n")
        writer.write("last")
    assert path.with_suffix(".log.1").exists()
    assert path.read_text(encoding="utf-8").endswith("last\n")
    assert len(list(tmp_path.iterdir())) == 2


def test_logging_setup_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    root = logging.getLogger()
    previous = list(root.handlers)
    level = root.level
    try:
        logger = logs.setup("test", tmp_path)
        stdout, stderr = sys.stdout, sys.stderr
        logs.setup("test", tmp_path)
        assert sys.stdout is stdout and sys.stderr is stderr
        added = [h for h in root.handlers if h not in previous]
        assert len(added) == 1
        assert added[0].maxBytes == 1024 * 1024 and added[0].backupCount == 3
        sys.stdout.write("stdout message")
        sys.excepthook(ValueError, ValueError("unhandled"), None)
        assert "stdout message" in (tmp_path / "test.log").read_text(encoding="utf-8")
        assert "unhandled" in (tmp_path / "test.log").read_text(encoding="utf-8")
    finally:
        for handler in list(root.handlers):
            if handler not in previous:
                root.removeHandler(handler)
                handler.close()
        root.setLevel(level)


@pytest.mark.parametrize("destination", ["null", "pipe", "file"])
def test_logging_setup_child_output(tmp_path, monkeypatch, destination):
    monkeypatch.setattr(subprocess, "Popen", _real_popen)
    code = "\n".join([
        "import sys",
        "from trayhost import logs",
        "stdout, stderr = sys.stdout, sys.stderr",
        f"logs.setup('test', {str(tmp_path)!r})",
        "logs.setup('test', " + repr(str(tmp_path)) + ")",
        ("assert isinstance(sys.stdout, logs.LogWriter) and isinstance(sys.stderr, logs.LogWriter)"
         if destination == "null" else
         "assert sys.stdout is stdout and sys.stderr is stderr"),
        "print('stdout regression')",
        "sys.stderr.write('stderr regression\\n')",
    ])
    with (tmp_path / "redirect.txt").open("w", encoding="utf-8") as output:
        target = {"null": subprocess.DEVNULL, "pipe": subprocess.PIPE, "file": output}[destination]
        result = _real_run([sys.executable, "-c", code], stdout=target, stderr=target,
                           stdin=subprocess.DEVNULL, text=True, check=True)
    content = (tmp_path / "test.log").read_text(encoding="utf-8")
    if destination == "null":
        assert "stdout regression" in content and "stderr regression" in content
    else:
        assert "regression" not in content
        received = (result.stdout + result.stderr if destination == "pipe" else
                    (tmp_path / "redirect.txt").read_text(encoding="utf-8"))
        assert "stdout regression" in received and "stderr regression" in received


def test_logging_stream_detection(tmp_path):
    assert logs._needs_log_writer(None)
    assert not logs._needs_log_writer(io.StringIO())
    assert not logs._needs_log_writer(logs.LogWriter(logging.getLogger("test"), logging.INFO))
    stream = io.StringIO()
    stream.close()
    assert logs._needs_log_writer(stream)
    with (tmp_path / "file.txt").open("w") as stream:
        assert not logs._needs_log_writer(stream)
    with (tmp_path / "file.txt").open("r") as stream:
        assert logs._needs_log_writer(stream)
    stream = Mock(closed=False)
    stream.fileno.return_value = -1
    assert logs._needs_log_writer(stream)
    stream.fileno.side_effect = OSError("fd なし")
    stream.write.side_effect = OSError("書き込み不可")
    assert logs._needs_log_writer(stream)


@pytest.mark.parametrize("kind, console, expected", [(2, 0, True), (2, 1, False), (3, 0, False), (1, 0, False)])
def test_logging_windows_device_detection(monkeypatch, kind, console, expected):
    monkeypatch.setattr(win32.msvcrt, "get_osfhandle", lambda fd: 123)
    monkeypatch.setattr(win32.kernel32, "GetFileType", lambda handle: kind)
    monkeypatch.setattr(win32.kernel32, "GetConsoleMode", lambda *args: console)
    assert win32.is_null_device(1) is expected


def test_logging_device_detection_failure(tmp_path, monkeypatch):
    def fail(fd):
        raise OSError("判定失敗")
    monkeypatch.setattr(win32, "is_null_device", fail)
    with (tmp_path / "file.txt").open("w") as stream:
        assert not logs._needs_log_writer(stream)
