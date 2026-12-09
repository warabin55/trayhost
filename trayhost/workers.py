"""Cooperative workers and a job-contained child supervisor."""
from dataclasses import dataclass
import inspect
import logging
import os
import subprocess
import threading
import time
import psutil
from .logs import RotatingFileWriter
from .win32 import JobObject

BACKOFF = (5, 10, 30, 60)


@dataclass(frozen=True)
class ExitInfo:
    """Why a worker failed: "exit" / "stale" / "health" / "spawn_error" / "error"
    (ChildSupervisor) or "exception" (ThreadWorker)."""
    reason: str
    returncode: int | None = None
    uptime: float = 0.0
    detail: str = ""


class _ChildFailure(Exception):
    def __init__(self, reason, detail, returncode=None):
        super().__init__(detail)
        self.reason, self.returncode = reason, returncode


def _accepts_info(func):
    try:
        params = inspect.signature(func).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.kind is p.VAR_KEYWORD or (p.name == "info" and p.kind in (
        p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)) for p in params)


class WorkerContext:
    def __init__(self, app=None):
        self.app = app
    def set_state(self, name, detail=""):
        if self.app:
            self.app.set_state(name, detail)
    def notify(self, message, key=None, title=None):
        return self.app.notify(message, key, title) if self.app else False


class Backoff:
    def __init__(self):
        self.failures = 0
    def next(self, uptime):
        if uptime >= 60:
            self.failures = 0
        delay = BACKOFF[min(self.failures, len(BACKOFF) - 1)]
        self.failures += 1
        return delay


class ThreadWorker:
    """report(state, detail[, info=ExitInfo]) replaces ctx.set_state when given;
    info is passed only to hooks that accept an ``info`` keyword (or **kwargs).
    stop_event: share an existing threading.Event as the stop flag.
    """

    def __init__(self, target, *, report=None, stop_event=None):
        self.target = target
        self.report = report
        self._report_info = report is not None and _accepts_info(report)
        self._shared_stop = stop_event is not None
        self.stopping = stop_event if stop_event is not None else threading.Event()
        self.thread = None
        self.last_exit = None

    def start(self, ctx=None):
        if self.thread is not None:
            raise RuntimeError("ワーカーは起動済みです")
        self.ctx = ctx or WorkerContext()
        self.thread = threading.Thread(target=self._run, name="trayhost-worker", daemon=False)
        self.thread.start()

    def _run(self):
        backoff = Backoff()
        while not self.stopping.is_set():
            started = time.monotonic()
            try:
                self.target(self.stopping, self.ctx)
                return
            except Exception as exc:
                logging.exception("ワーカーが停止しました")
                uptime = time.monotonic() - started
                self.last_exit = ExitInfo("exception", None, uptime, str(exc))
                self._report("error", str(exc), self.last_exit)
                if self.stopping.wait(backoff.next(time.monotonic() - started)):
                    return

    def _report(self, state, detail="", info=None):
        self.state = state
        try:
            if self.report is None:
                self.ctx.set_state(state, detail)
            elif self._report_info:
                self.report(state, detail, info=info)
            else:
                self.report(state, detail)
        except Exception:
            logging.exception("report フック失敗")

    def stop(self):
        self.stopping.set()

    def join(self, timeout=None):
        if self.thread:
            self.thread.join(timeout)

    def is_alive(self):
        return bool(self.thread and self.thread.is_alive())


def stop_tree(process, timeout=3):
    """psutil Process instances retain identity and check PID reuse on signals."""
    try:
        processes = process.children(recursive=True) + [process]
    except psutil.NoSuchProcess:
        return
    for proc in reversed(processes):
        try:
            proc.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(processes, timeout=timeout)
    for proc in alive:
        try:
            proc.kill()
        except psutil.NoSuchProcess:
            pass
    if alive:
        _, remaining = psutil.wait_procs(alive, timeout=3)
        if remaining:
            raise psutil.TimeoutExpired(3, pid=process.pid)


class ChildSupervisor(ThreadWorker):
    """Supervise one child process.

    argv / env may be callables evaluated on every spawn (e.g. refreshed secrets).
    report(state, detail) receives "starting" / "running" / "error" / "stopped" /
    "external"; by default it is forwarded to ctx.set_state. A hook that accepts
    ``info`` also gets the ExitInfo for "error" (None otherwise); see last_exit.
    on_line(line) may return a replacement line or None to drop it from the log.
    """

    def __init__(self, argv, cwd, env, log_path, health=None, grace=120, *,
                 on_line=None, stale_seconds=None, report=None, external=None,
                 log_max_bytes=5 * 1024 * 1024, log_backups=1, name="child", stop_event=None):
        super().__init__(None, report=report, stop_event=stop_event)
        self.argv, self.cwd, self.env = argv, cwd, env
        self.log_path, self.health, self.grace = log_path, health, grace
        self.on_line, self.stale_seconds, self.external = on_line, stale_seconds, external
        self.log_max_bytes, self.log_backups, self.name = log_max_bytes, log_backups, name
        self.restarting = threading.Event()
        self.wake = threading.Event()
        self.enabled = threading.Event()
        self.enabled.set()
        self.child = self.job = self.reader = None
        self.created = None
        self.last_output = time.monotonic()
        self.state = "stopped"

    def _sleep(self, seconds):
        """wake.wait that also notices a shared stop_event set from outside."""
        if not self._shared_stop:
            return self.wake.wait(seconds)
        deadline = time.monotonic() + seconds
        while not self.stopping.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            if self.wake.wait(min(remaining, 0.5)):
                return True
        return True

    def restart(self):
        self.restarting.set()
        self.wake.set()

    def pause(self):
        """Stop the child but keep the supervisor alive; resume() starts it again."""
        self.enabled.clear()
        self.wake.set()

    def resume(self):
        self.enabled.set()
        self.wake.set()

    @property
    def paused(self):
        return not self.enabled.is_set()

    @property
    def pid(self):
        return self.child.pid if self.child else None

    def stop(self):
        super().stop()
        self.enabled.set()
        self.wake.set()

    def _resolve(self, value):
        return value() if callable(value) else value

    def _drain(self, stream):
        import codecs
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        pending = ""
        with stream, RotatingFileWriter(self.log_path, self.log_max_bytes, self.log_backups) as writer:
            def emit(line):
                if self.on_line is not None:
                    try:
                        line = self.on_line(line)
                    except Exception:
                        logging.exception("on_line フック失敗")
                if line is not None:
                    writer.write(line + "\n")
            while chunk := stream.read1(8192):
                self.last_output = time.monotonic()
                pending += decoder.decode(chunk)
                while "\n" in pending:
                    line, pending = pending.split("\n", 1)
                    emit(line.rstrip("\r"))
                while len(pending) >= 65536:
                    emit(pending[:65536])
                    pending = pending[65536:]
            pending += decoder.decode(b"", final=True)
            if pending:
                emit(pending.rstrip("\r"))

    def _cleanup(self):
        try:
            if self.child and self.created is not None:
                try:
                    proc = psutil.Process(self.child.pid)
                    if abs(proc.create_time() - self.created) <= 1:
                        stop_tree(proc)
                except psutil.NoSuchProcess:
                    pass
        except Exception:
            logging.exception("子プロセスツリーの停止失敗 (%s)", self.name)
        finally:
            job, child, reader = self.job, self.child, self.reader
            self.job = None
            self.child = self.reader = None
            self.created = None
            try:
                if job:
                    job.close()  # Includes descendants of an already-exited launcher.
            except Exception:
                logging.exception("JobObject の終了失敗 (%s)", self.name)
            try:
                if child:
                    child.wait(timeout=3)
            except Exception:
                logging.exception("子プロセスの終了待ち失敗 (%s)", self.name)
            try:
                if reader:
                    reader.join(timeout=3)
            except Exception:
                logging.exception("出力スレッドの終了待ち失敗 (%s)", self.name)

    def _healthy(self):
        try:
            return bool(self.health())
        except Exception:
            logging.exception("ヘルスチェック失敗")
            return False

    def _idle(self):
        """Paused or external: no child. Returns when a child may be spawned."""
        while not self.stopping.is_set():
            self.wake.clear()
            if not self.enabled.is_set():
                if self.state != "stopped":
                    self._report("stopped")
            elif self.external is not None and self._safe_external():
                if self.state != "external":
                    self._report("external")
            else:
                return
            self._sleep(5)

    def _safe_external(self):
        try:
            return bool(self.external())
        except Exception:
            logging.exception("external 判定失敗")
            return False

    def _run(self):
        backoff = Backoff()
        while not self.stopping.is_set():
            started = time.monotonic()
            try:
                self._supervise(backoff)
                return
            except Exception as exc:
                logging.exception("監視ループの想定外エラー (%s)", self.name)
                uptime = time.monotonic() - started
                self.last_exit = ExitInfo("error", None, uptime, str(exc))
                self._report("error", str(exc), self.last_exit)
                self._cleanup()
                if self.stopping.is_set():
                    return
                # Independent of the normal wake/idle path, which may have failed.
                if self.stopping.wait(backoff.next(uptime)):
                    return

    def _supervise(self, backoff):
        while not self.stopping.is_set():
            self._idle()
            if self.stopping.is_set():
                return
            self.restarting.clear()
            self.wake.clear()
            started = time.monotonic()
            failed = False
            spawned = False
            try:
                try:
                    self.job = JobObject()
                    env = self._resolve(self.env)
                    self.child = self.job.spawn(list(self._resolve(self.argv)), cwd=self.cwd,
                        env=None if env is None else {**os.environ, **env},
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                    self.created = psutil.Process(self.child.pid).create_time()
                    self.last_output = time.monotonic()
                    self.reader = threading.Thread(target=self._drain, args=(self.child.stdout,),
                                                   name=f"trayhost-output-{self.name}", daemon=True)
                    self.reader.start()
                except Exception as exc:
                    raise _ChildFailure("spawn_error", str(exc)) from exc
                spawned = True
                started = time.monotonic()
                next_health, failures = started, 0
                self._report("starting" if self.health else "running")
                while not (self.stopping.is_set() or self.restarting.is_set() or not self.enabled.is_set()):
                    if self.child.poll() is not None:
                        code = self.child.returncode
                        raise _ChildFailure("exit", f"{self.name} が終了しました (code {code})", code)
                    now = time.monotonic()
                    if self.stale_seconds and now - self.last_output > self.stale_seconds:
                        raise _ChildFailure("stale", f"{self.name} の出力が {self.stale_seconds} 秒ありません")
                    if self.health and now >= next_health:
                        next_health = now + 10
                        if self._healthy():
                            failures = 0
                            if self.state != "running":
                                self._report("running")
                        elif now - started >= self.grace:
                            failures += 1
                            if failures >= 3:
                                raise _ChildFailure("health", "ヘルスチェックが連続3回失敗")
                    self.wake.wait(0.2)
                    self.wake.clear()
            except Exception as exc:
                failed = True
                logging.exception("子プロセス監視エラー (%s)", self.name)
                if isinstance(exc, _ChildFailure):
                    reason, code = exc.reason, exc.returncode
                else:
                    reason, code = "error", None
                uptime = time.monotonic() - started if spawned else 0.0
                self.last_exit = ExitInfo(reason, code, uptime, str(exc))
                self._report("error", str(exc), self.last_exit)
            finally:
                uptime = time.monotonic() - started
                self._cleanup()
            if self.stopping.is_set():
                return
            if failed and not self.restarting.is_set():
                self.wake.clear()
                self._sleep(backoff.next(uptime))
