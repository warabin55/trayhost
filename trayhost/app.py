"""Main-thread tray loop with queued menu commands and bounded shutdown."""
import logging
import os
import queue
import threading
import time
from functools import lru_cache
from PIL import Image, ImageDraw, ImageFont
import pystray
from . import logs, pidfile
from .colors import Color
from .win32 import SingleInstance, AlreadyRunning, StopEvent, JobObject
from .workers import WorkerContext


def _load_font():
    try:
        return ImageFont.truetype("segoeuib.ttf", 36)
    except OSError:
        try:
            return ImageFont.load_default(size=36)
        except (TypeError, OSError):
            return ImageFont.load_default()


font = _load_font()


@lru_cache(maxsize=4)
def _base_icon(path):
    """アプリアイコン画像を 64x64 で読み込む。読めなければ None（letter アイコンへフォールバック）。"""
    try:
        with Image.open(path) as source:
            return source.convert("RGBA").resize((64, 64), Image.LANCZOS)
    except (OSError, ValueError):
        return None


@lru_cache(maxsize=128)
def icon_image(color, letter, icon=None):
    """icon（画像パス文字列）があればそれに状態色のバッジを重ね、なければ色付きの丸＋letter。"""
    base = _base_icon(icon) if icon else None
    if base is not None:
        image = base.copy()
        ImageDraw.Draw(image).ellipse((36, 36, 62, 62), fill=color, outline="white", width=3)
        return image
    image = Image.new("RGBA", (64, 64))
    draw = ImageDraw.Draw(image)
    draw.ellipse((4, 4, 60, 60), fill=color)
    draw.text((32, 32), letter, fill="white", font=font, anchor="mm")
    return image


DEFAULT_STATES = {
    "running": Color.OK, "starting": Color.WARN, "retry": Color.WARN,
    "error": Color.ERROR, "stopped": Color.IDLE, "bypass": Color.IDLE,
    "external": Color.INFO,
}


class TrayApp:
    def __init__(self, config, states=None, initial_state="retry", *,
                 job_self=False, stop_timeout=10, on_start=None):
        """states are merged over DEFAULT_STATES (the names ChildSupervisor reports).

        job_self: put this process in a KILL_ON_JOB_CLOSE job so that browsers or
        helpers the app spawns directly cannot outlive a crash.
        on_start(app): runs once this process owns the single instance, before any
        worker starts (one-time migrations). If it raises, run() returns 1.
        """
        self.config = config
        self.on_start = on_start
        self.states = {**DEFAULT_STATES, **(states or {})}
        self.job_self, self.stop_timeout = job_self, stop_timeout
        self._job = None
        self.workers = []
        self._retiring = []  # removed with wait=False; still joined on exit
        self.running = False
        for name, color in self.states.items():
            if (not isinstance(color, tuple) or len(color) not in (3, 4)
                    or any(type(value) is not int or not 0 <= value <= 255 for value in color)):
                raise ValueError(f"states[{name!r}] の色は各値 0-255 の int の RGB/RGBA タプルで指定してください")
        if initial_state not in self.states:
            raise ValueError("initial_state が states にありません")
        self.state, self.detail = initial_state, ""
        self.icon = None
        self.commands = queue.Queue()
        self.done = threading.Event()
        self.lock = threading.RLock()
        self.notified = set()
        self.menu = []

    def add_menu(self, text, action, checked=None, default=False, enabled=True):
        # Public callables take no arguments; pystray callables receive a MenuItem.
        def dynamic(value):
            return (lambda item: value()) if callable(value) else value
        self.menu.append(pystray.MenuItem(dynamic(text),
            lambda icon, item: self.commands.put(action), checked=dynamic(checked),
            default=default, enabled=dynamic(enabled)))

    def add_separator(self):
        self.menu.append(pystray.Menu.SEPARATOR)

    @property
    def title(self):
        return f"{self.config.name}: {self.state} {self.detail}"[:127]

    def set_state(self, name, detail=""):
        if name not in self.states:
            raise ValueError(f"未定義の状態: {name}")
        with self.lock:
            if (name, detail) == (self.state, self.detail):
                return
            if name != self.state:
                self.notified.clear()  # A detail-only change must not re-arm notifications.
            self.state, self.detail = name, detail
            if self.icon:
                self.icon.icon = self._icon_image(name)
                self.icon.title = self.title
                self.icon.update_menu()

    def notify(self, message, key=None, title=None):
        """Balloon notification. Returns False when it could not be shown."""
        with self.lock:
            if key is not None and key in self.notified:
                return True
            if not self.icon:
                return False
            try:
                self.icon.notify(message, title or self.config.name)
            except Exception:
                logging.exception("通知の表示に失敗")
                return False
            if key is not None:
                self.notified.add(key)
            return True

    def add_worker(self, worker):
        """Start a worker now (or with run()); it is stopped on exit."""
        with self.lock:
            self.workers.append(worker)
            if self.running:
                worker.start(WorkerContext(self))
        return worker

    def remove_worker(self, worker, timeout=10, wait=True):
        """wait=False only signals the stop (safe from a GUI thread); the worker is
        still joined when the app exits."""
        with self.lock:
            if worker in self.workers:
                self.workers.remove(worker)
            if not wait:
                self._retiring = [w for w in self._retiring if w.is_alive()]
                self._retiring.append(worker)
        worker.stop()
        if wait:
            worker.join(timeout)

    def _stop_workers(self, logger):
        with self.lock:
            workers = self.workers + [w for w in self._retiring if w not in self.workers]
        for worker in workers:
            worker.stop()
        deadline = time.monotonic() + self.stop_timeout
        stuck = []
        for worker in workers:
            worker.join(max(0, deadline - time.monotonic()))
            if worker.is_alive():
                stuck.append(worker)
        if stuck:
            logger.critical("ワーカーが%s秒以内に停止しませんでした: %s", self.stop_timeout,
                            ", ".join(type(w).__name__ for w in stuck))
            logging.shutdown()
            os._exit(1)

    def clear_notify(self, key):
        with self.lock:
            self.notified.discard(key)

    def stop(self):
        self.done.set()
        if self.icon:
            self.icon.stop()

    def _dispatch(self):
        while not self.done.is_set():
            try:
                action = self.commands.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                action()
            except Exception:
                logging.exception("メニュー処理失敗")

    def _ensure_tray_icon_present(self):
        with self.lock:
            if self.icon and self.icon.visible:
                self.icon._show()  # NIM_ADD only: never hide/show periodically.

    def _repair(self):
        while not self.done.wait(5):
            try:
                self._ensure_tray_icon_present()
            except Exception:
                logging.exception("トレイアイコン再登録失敗")

    def _icon_image(self, state):
        icon = getattr(self.config, "icon", None)
        return icon_image(self.states[state], self.config.letter, str(icon) if icon else None)

    def _make_icon(self):
        items = list(self.menu)
        def enqueue(action):
            return lambda icon, item: self.commands.put(action)
        for text, action in (
            ("ログを開く", lambda: os.startfile(str(
                self.config.log_path if self.config.log_path.exists() else self.config.log_dir))),
            ("ログフォルダを開く", lambda: os.startfile(str(self.config.log_dir))),
            ("終了", self.stop),
        ):
            items.append(pystray.MenuItem(text, enqueue(action)))
        return pystray.Icon(self.config.id, self._icon_image(self.state),
                            self.title, pystray.Menu(*items))

    def run(self, worker=None, *more_workers):
        """Block on the main thread. Accepts zero or more workers (or a list)."""
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("TrayApp.run はメインスレッドで呼んでください")
        logger = logs.setup(self.config.id, self.config.log_dir)
        try:
            singleton = SingleInstance(self.config.id)
        except AlreadyRunning:
            logger.info("既に起動中です")
            return 0
        if self.job_self:
            # Grandchildren the app spawns itself (browsers, helpers) die with us.
            self._job = JobObject()
            self._job.assign_current_process()
        initial = list(worker) if isinstance(worker, (list, tuple)) else ([worker] if worker else [])
        initial += list(more_workers)
        with singleton:
            try:
                pidfile.write(self.config.pid_path, self.config.id)
                if self.on_start is not None:
                    try:
                        self.on_start(self)
                    except Exception:
                        logger.exception("on_start 失敗。起動を中止します")
                        return 1
                with StopEvent(self.config.id) as event:
                    event.wait_thread(self.stop)
                    threads = [threading.Thread(target=fn, name=name, daemon=True)
                               for fn, name in ((self._dispatch, "trayhost-commands"), (self._repair, "trayhost-repair"))]
                    for thread in threads:
                        thread.start()
                    try:
                        with self.lock:
                            self.running = True
                            self.workers.extend(initial)
                            for each in self.workers:
                                each.start(WorkerContext(self))
                        while not self.done.is_set():
                            try:
                                with self.lock:
                                    self.icon = self._make_icon()
                                def setup(icon):
                                    if self.done.is_set():
                                        icon.stop()
                                    else:
                                        icon.visible = True
                                self.icon.run(setup=setup)
                            except Exception:
                                logger.exception("トレイループ停止。5秒後に再作成します")
                            finally:
                                with self.lock:
                                    if self.icon:
                                        self.icon.stop()
                                    self.icon = None
                            if not self.done.is_set():
                                self.done.wait(5)
                    finally:
                        self.done.set()
                        with self.lock:
                            self.running = False
                        self._stop_workers(logger)
                        self.stop()
                        for thread in threads:
                            thread.join(timeout=1)
            finally:
                pidfile.remove_if_own(self.config.pid_path)
        return 0
