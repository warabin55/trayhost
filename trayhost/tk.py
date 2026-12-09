"""All Tk objects, including their destruction, stay on one dedicated thread."""
from concurrent.futures import Future
import logging
import queue
import threading


class TkThread:
    def __init__(self):
        self.queue = queue.Queue()
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._run, name="trayhost-tk", daemon=True)
        self.thread.start()

    def call(self, fn):
        """Schedule fn(root); return a Future. Never retain Tk objects outside fn."""
        future = Future()
        if self.stopping.is_set():
            future.set_exception(RuntimeError("TkThread は停止済みです"))
        else:
            self.queue.put((fn, future))
        return future

    def _run(self):
        import tkinter as tk
        root = None
        token = None
        try:
            while not self.stopping.is_set():
                try:
                    if root is None:
                        root = tk.Tk()
                        root.withdraw()
                    def poll():
                        nonlocal token
                        if self.stopping.is_set():
                            root.quit()
                            return
                        while True:
                            try:
                                fn, future = self.queue.get_nowait()
                            except queue.Empty:
                                break
                            if future.set_running_or_notify_cancel():
                                try:
                                    future.set_result(fn(root))
                                except BaseException as exc:
                                    future.set_exception(exc)
                        token = root.after(200, poll)
                    token = root.after(200, poll)
                    root.mainloop()
                    # A quit() restarts the loop on the same root; only a destroyed
                    # Tcl root is recreated, always on this same thread.
                    try:
                        root.after_cancel(token)
                        root.winfo_exists()
                    except tk.TclError:
                        root = None
                except Exception:
                    logging.exception("Tk mainloop が停止しました")
                    if root is not None:
                        try:
                            root.after_cancel(token)
                            root.winfo_exists()
                        except tk.TclError:
                            root = None
                if not self.stopping.is_set():
                    self.stopping.wait(0.2)
        finally:
            if root is not None:
                try:
                    root.destroy()
                except tk.TclError:
                    pass
                root = None
            while not self.queue.empty():
                _, future = self.queue.get_nowait()
                if not future.done():
                    future.set_exception(RuntimeError("TkThread が停止しました"))

    def stop(self):
        self.stopping.set()

    def join(self, timeout=None):
        self.thread.join(timeout)
