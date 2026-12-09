from concurrent.futures import Future
from unittest.mock import Mock
import queue
import sys
import threading
from types import SimpleNamespace
from trayhost.tk import TkThread


def test_tk_root_reused_and_calls_run_on_owner_thread(monkeypatch):
    identities = []
    roots = []
    host = TkThread.__new__(TkThread)
    host.queue = queue.Queue()
    host.stopping = threading.Event()
    class Root:
        def __init__(self):
            self.callbacks = {}
            self.counter = 0
            self.loops = 0
            roots.append(self)
            identities.append(threading.get_ident())
        def withdraw(self):
            pass
        def after(self, milliseconds, callback):
            assert milliseconds == 200
            self.counter += 1
            self.callbacks[self.counter] = callback
            return self.counter
        def after_cancel(self, token):
            self.callbacks.pop(token, None)
        def winfo_exists(self):
            return True
        def mainloop(self):
            self.loops += 1
            callback = self.callbacks.pop(next(iter(self.callbacks)))
            callback()
            if self.loops == 2:
                host.stop()
        def destroy(self):
            identities.append(threading.get_ident())
        def quit(self):
            pass
    monkeypatch.setitem(sys.modules, "tkinter", SimpleNamespace(Tk=Root, TclError=RuntimeError))
    future = host.call(lambda root: (identities.append(threading.get_ident()), 42)[1])
    host.thread = threading.Thread(target=host._run)
    host.thread.start()
    host.join(2)
    assert not host.thread.is_alive()
    assert future.result() == 42
    assert len(roots) == 1 and roots[0].loops == 2
    assert identities == [host.thread.ident] * 3
    assert host.call(lambda root: None).exception() is not None
