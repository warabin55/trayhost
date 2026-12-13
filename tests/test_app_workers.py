from contextlib import nullcontext
from unittest.mock import Mock
import io
import threading
import pytest
from trayhost import Color, TrayApp, WorkerContext
from trayhost import app as app_module, workers, health


def test_state_notification_menu_and_repair(cfg):
    app = TrayApp(cfg)
    app.icon = Mock(visible=True)
    app.set_state("running", "詳細" * 100)
    assert len(app.icon.title) == 127
    image = app.icon.icon
    app.set_state("running", "詳細" * 100)
    assert app.icon.icon is image
    assert app.icon.update_menu.call_count == 1
    app.notify("hello", "once")
    app.notify("hello", "once")
    assert app.icon.notify.call_count == 1
    app.clear_notify("once")
    app.notify("hello", "once")
    app.set_state("bypass")
    app.notify("hello", "once")
    assert app.icon.notify.call_count == 3
    app._ensure_tray_icon_present()
    app.icon._show.assert_called_once()
    assert app.icon.visible is True
    action = Mock()
    app.add_menu(lambda: "dynamic", action, checked=lambda: True, enabled=lambda: True)
    item = app.menu[0]
    assert item.text == "dynamic" and item.checked and item.enabled
    item(None)
    action.assert_not_called()
    app.commands.get_nowait()()
    action.assert_called_once()
    app.add_separator()
    app._make_icon()
    assert app_module.icon_image(Color.IDLE, "A").size == (64, 64)
    assert app_module.icon_image(Color.IDLE, "A") is app_module.icon_image(Color.IDLE, "A")


def test_palette_and_default_states(cfg):
    assert Color.OK == (46, 204, 113)
    assert Color.WARN == (241, 196, 15)
    assert Color.ERROR == (231, 76, 60)
    assert Color.IDLE == (149, 165, 166)
    assert Color.INFO == (52, 152, 219)
    assert TrayApp(cfg).states == {
        "running": Color.OK, "starting": Color.WARN, "retry": Color.WARN,
        "error": Color.ERROR, "stopped": Color.IDLE, "bypass": Color.IDLE,
        "external": Color.INFO,
    }
    # App states are merged over the defaults ChildSupervisor reports.
    assert TrayApp(cfg, {"linked": Color.OK}).states["stopped"] == Color.IDLE


@pytest.mark.parametrize("color", [
    "seagreen", "crimson", "#ffffff", [1, 2, 3], None, 123,
    (), (1, 2), (1, 2, 3, 4, 5), (-1, 2, 3), (1, 256, 3),
    (1, 2, 3, 256), (1.0, 2, 3), (True, 2, 3),
])
def test_invalid_state_color(cfg, color):
    with pytest.raises(ValueError, match="RGB/RGBA"):
        TrayApp(cfg, states={"retry": Color.WARN, "other": color})


@pytest.mark.parametrize("color", [Color.OK, (0, 255, 12), (12, 34, 56, 128)])
def test_icon_pixels_and_custom_colors(cfg, color):
    app = TrayApp(cfg, states={"retry": color})
    image = app_module.icon_image(app.states["retry"], "H")
    assert image.size == (64, 64)
    assert image.mode == "RGBA"
    assert (255, 255, 255, 255) in [
        image.getpixel((x, y)) for x in range(28, 37) for y in range(28, 37)
    ]
    expected = color if len(color) == 4 else (*color, 255)
    for point in [(4, 32), (60, 32), (32, 4), (32, 60)]:
        assert image.getpixel(point) == expected
    for point in [(3, 32), (61, 32), (32, 3), (32, 61)]:
        assert image.getpixel(point) == (0, 0, 0, 0)


@pytest.mark.parametrize("fallback_error", [None, TypeError(), OSError()])
def test_font_fallback(monkeypatch, fallback_error):
    expected = object()
    truetype = Mock(side_effect=OSError())
    default = Mock(side_effect=[fallback_error, expected] if fallback_error else [expected])
    monkeypatch.setattr(app_module.ImageFont, "truetype", truetype)
    monkeypatch.setattr(app_module.ImageFont, "load_default", default)
    assert app_module._load_font() is expected
    truetype.assert_called_once_with("segoeuib.ttf", 36)
    assert default.call_args_list[0].kwargs == {"size": 36}
    if fallback_error:
        assert default.call_args_list[1].args == ()
        assert default.call_args_list[1].kwargs == {}


def test_icon_reuses_module_font(monkeypatch):
    truetype, default = Mock(), Mock()
    monkeypatch.setattr(app_module.ImageFont, "truetype", truetype)
    monkeypatch.setattr(app_module.ImageFont, "load_default", default)
    app_module.icon_image.cache_clear()
    app_module.icon_image(Color.INFO, "X")
    app_module.icon_image(Color.ERROR, "Y")
    truetype.assert_not_called()
    default.assert_not_called()


def test_dispatch_is_dedicated_thread(cfg):
    app = TrayApp(cfg)
    identities = []
    def action():
        identities.append(threading.get_ident())
        app.done.set()
    app.commands.put(action)
    thread = threading.Thread(target=app._dispatch)
    thread.start()
    thread.join(2)
    assert identities == [thread.ident]
    assert thread.ident != threading.get_ident()


def mock_lifecycle(monkeypatch):
    monkeypatch.setattr(app_module.logs, "setup", Mock(return_value=Mock()))
    monkeypatch.setattr(app_module, "SingleInstance", lambda app_id: nullcontext())
    monkeypatch.setattr(app_module, "StopEvent", lambda app_id: nullcontext(Mock()))
    write, remove = Mock(), Mock()
    monkeypatch.setattr(app_module.pidfile, "write", write)
    monkeypatch.setattr(app_module.pidfile, "remove_if_own", remove)
    return write, remove


def test_app_lifecycle_and_recovery(cfg, monkeypatch):
    write, remove = mock_lifecycle(monkeypatch)
    app = TrayApp(cfg)
    first, second = Mock(), Mock()
    first.run.side_effect = RuntimeError("tray failed")
    def run(setup):
        setup(second)
        app.stop()
    second.run.side_effect = run
    monkeypatch.setattr(app, "_make_icon", Mock(side_effect=[first, second]))
    # Keep actual Event synchronization, shorten only the retry delay.
    wait = app.done.wait
    monkeypatch.setattr(app.done, "wait", lambda timeout=None: wait(0.001 if timeout == 5 else timeout))
    worker = Mock()
    worker.is_alive.return_value = False
    assert app.run(worker) == 0
    write.assert_called_once_with(cfg.pid_path, cfg.id)
    remove.assert_called_once_with(cfg.pid_path)
    worker.start.assert_called_once()
    worker.stop.assert_called_once()
    assert worker.join.call_count == 1 and 9 <= worker.join.call_args.args[0] <= 10
    assert first.run.call_count == second.run.call_count == 1


def test_already_running_and_worker_timeout(cfg, monkeypatch):
    write, remove = mock_lifecycle(monkeypatch)
    monkeypatch.setattr(app_module, "SingleInstance", Mock(side_effect=app_module.AlreadyRunning()))
    assert TrayApp(cfg).run() == 0
    write.assert_not_called()
    mock_lifecycle(monkeypatch)
    app = TrayApp(cfg)
    icon = Mock()
    icon.run.side_effect = lambda **kwargs: app.stop()
    monkeypatch.setattr(app, "_make_icon", lambda: icon)
    worker = Mock()
    worker.is_alive.return_value = True
    monkeypatch.setattr(app_module.logging, "shutdown", Mock())
    exit_mock = Mock(side_effect=SystemExit(1))
    monkeypatch.setattr(app_module.os, "_exit", exit_mock)
    with pytest.raises(SystemExit):
        app.run(worker)
    exit_mock.assert_called_once_with(1)


def test_http_health(monkeypatch):
    response = Mock(status=200)
    monkeypatch.setattr(health.urllib.request, "urlopen", Mock(return_value=nullcontext(response)))
    assert health.http_ok("http://localhost/health")
    response.status = 503
    assert not health.http_ok("http://localhost/health")
    monkeypatch.setattr(health.urllib.request, "urlopen", Mock(side_effect=OSError()))
    assert not health.http_ok("http://localhost/health")


def test_supervisor_health_grace_and_cleanup(cfg, monkeypatch):
    clock = [0]
    monkeypatch.setattr(workers.time, "monotonic", lambda: clock[0])
    supervisor = workers.ChildSupervisor(["python"], cfg.project_dir, {}, cfg.log_dir / "child.log",
                                         health=Mock(return_value=False), grace=20)
    supervisor.ctx = Mock()
    child = Mock(pid=123, stdout=io.BytesIO(b"hello\n"))
    child.poll.return_value = None
    job = Mock()
    job.spawn.return_value = child
    monkeypatch.setattr(workers, "JobObject", lambda: job)
    proc = Mock()
    proc.create_time.return_value = 100
    monkeypatch.setattr(workers.psutil, "Process", lambda *a: proc)
    kill = Mock()
    monkeypatch.setattr(workers, "stop_tree", kill)
    waits = []
    def wait(delay):
        waits.append(delay)
        if delay == 0.2:
            clock[0] += 10
        else:
            supervisor.stop()
    monkeypatch.setattr(supervisor.wake, "wait", wait)
    supervisor._run()
    assert supervisor.health.call_count == 5  # t=0,10 grace; t=20,30,40 failures
    assert waits[-1] == 5
    kill.assert_called_once_with(proc)
    job.close.assert_called_once()
    assert (cfg.log_dir / "child.log").read_text() == "hello\n"


def test_supervisor_intentional_restart_no_backoff(cfg, monkeypatch):
    supervisor = workers.ChildSupervisor(["python"], cfg.project_dir, None, cfg.log_dir / "child.log")
    supervisor.ctx = Mock()
    child = Mock(pid=123, stdout=io.BytesIO())
    def poll():
        supervisor.restart()
        return None
    child.poll.side_effect = poll
    job = Mock()
    job.spawn.return_value = child
    monkeypatch.setattr(workers, "JobObject", lambda: job)
    monkeypatch.setattr(workers.psutil, "Process", lambda *a: Mock(create_time=lambda: 100))
    cleanups = []
    def cleanup():
        cleanups.append(1)
        if len(cleanups) == 2:
            supervisor.stop()
        supervisor.reader.join(2)
        child.stdout = io.BytesIO()
    monkeypatch.setattr(supervisor, "_cleanup", cleanup)
    delay = Mock()
    monkeypatch.setattr(workers.Backoff, "next", delay)
    supervisor._run()
    assert job.spawn.call_count == 2
    delay.assert_not_called()


def _fake_spawn(monkeypatch, supervisor, stdout=b""):
    def make_child(*args, **kwargs):
        child = Mock(pid=123, stdout=io.BytesIO(stdout))
        child.poll.return_value = None
        return child
    job = Mock()
    job.spawn.side_effect = make_child
    child = None
    monkeypatch.setattr(workers, "JobObject", lambda: job)
    proc = Mock()
    proc.create_time.return_value = 100
    monkeypatch.setattr(workers.psutil, "Process", lambda *a: proc)
    monkeypatch.setattr(workers, "stop_tree", Mock())
    return child, job


def test_supervisor_on_line_filters_and_rewrites(cfg, monkeypatch):
    seen = []
    def on_line(line):
        seen.append(line)
        return None if "drop" in line else line.replace("secret", "***")
    supervisor = workers.ChildSupervisor(["python"], cfg.project_dir, None, cfg.log_dir / "c.log",
                                         on_line=on_line)
    supervisor._drain(io.BytesIO("a secret\r\ndrop me\n途中".encode("utf-8")))
    assert seen == ["a secret", "drop me", "途中"]
    assert (cfg.log_dir / "c.log").read_text(encoding="utf-8") == "a ***\n途中\n"


def test_supervisor_callable_env_argv_report_and_health_ready(cfg, monkeypatch):
    reports = []
    calls = []
    supervisor = workers.ChildSupervisor(lambda: ["py", str(len(calls))], cfg.project_dir,
                                         lambda: calls.append(1) or {"TOKEN": "x"},
                                         cfg.log_dir / "c.log", health=Mock(side_effect=[False, True]),
                                         report=lambda s, d="": reports.append(s))
    child, job = _fake_spawn(monkeypatch, supervisor)
    ticks = [0]
    def wait(delay):
        ticks[0] += 1
        if ticks[0] > 3:
            supervisor.stop()
    monkeypatch.setattr(supervisor.wake, "wait", wait)
    clock = [0]
    def monotonic():
        clock[0] += 5
        return clock[0]
    monkeypatch.setattr(workers.time, "monotonic", monotonic)
    supervisor._run()
    args, kwargs = job.spawn.call_args
    assert args[0] == ["py", "1"]  # env is evaluated first and kwargs["env"]["TOKEN"] == "x"
    assert reports[:2] == ["starting", "running"]


def test_supervisor_stale_output_restarts(cfg, monkeypatch):
    reports = []
    supervisor = workers.ChildSupervisor(["py"], cfg.project_dir, None, cfg.log_dir / "c.log",
                                         stale_seconds=30, report=lambda s, d="": reports.append((s, d)))
    _fake_spawn(monkeypatch, supervisor)
    clock = [0]
    monkeypatch.setattr(workers.time, "monotonic", lambda: clock[0])
    def wait(delay):
        if delay == 0.2:
            clock[0] += 20
        else:
            supervisor.stop()
    monkeypatch.setattr(supervisor.wake, "wait", wait)
    supervisor._run()
    assert any(s == "error" and "30" in d for s, d in reports)


def test_supervisor_pause_resume_and_external(cfg, monkeypatch):
    reports = []
    external = [True]
    supervisor = workers.ChildSupervisor(["py"], cfg.project_dir, None, cfg.log_dir / "c.log",
                                         external=lambda: external[0],
                                         report=lambda s, d="": reports.append(s))
    child, job = _fake_spawn(monkeypatch, supervisor)
    steps = iter([
        lambda: external.__setitem__(0, False),   # external -> spawn
        lambda: supervisor.pause(),               # running -> stopped
        lambda: None,
        lambda: supervisor.resume(),              # stopped -> spawn again
        lambda: supervisor.stop(),
    ])
    def wait(delay):
        next(steps, supervisor.stop)()
    monkeypatch.setattr(supervisor.wake, "wait", wait)
    supervisor._run()
    assert reports[:4] == ["external", "running", "stopped", "running"]
    assert job.spawn.call_count == 2


def test_app_multiple_workers_add_remove_and_notify_title(cfg):
    app = TrayApp(cfg)
    w1, w2, w3 = Mock(), Mock(), Mock()
    for w in (w1, w2, w3):
        w.is_alive.return_value = False
    app.workers.extend([w1, w2])
    app.running = True
    app.add_worker(w3)
    w3.start.assert_called_once()
    app.remove_worker(w2)
    w2.stop.assert_called_once()
    assert app.workers == [w1, w3]
    app._stop_workers(Mock())
    w1.stop.assert_called_once() and w3.stop.assert_called_once()
    assert app.notify("x") is False  # no icon yet
    app.icon = Mock()
    assert app.notify("x", title="T") is True
    app.icon.notify.assert_called_with("x", "T")
    app.icon.notify.side_effect = RuntimeError("balloon")
    assert app.notify("y") is False


def test_detail_change_does_not_rearm_notification(cfg):
    app = TrayApp(cfg)
    app.icon = Mock()
    app.set_state("error", "a")
    app.notify("boom", key="k")
    app.set_state("error", "b")
    app.notify("boom", key="k")
    assert app.icon.notify.call_count == 1
    app.set_state("running")
    app.set_state("error", "c")
    app.notify("boom", key="k")
    assert app.icon.notify.call_count == 2


def test_health_helpers(monkeypatch):
    import socket
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]
    try:
        assert health.port_in_use(port)
    finally:
        server.close()
    assert not health.port_in_use(port)
    stop = threading.Event()
    stop.set()
    assert health.wait_for_network(stop) is False



def _run_supervisor_once(monkeypatch, supervisor, child=None, job=None):
    if job is None:
        job = Mock()
        job.spawn.return_value = child
    monkeypatch.setattr(workers, "JobObject", lambda: job)
    monkeypatch.setattr(workers.psutil, "Process", lambda *a: Mock(create_time=lambda: 100))
    monkeypatch.setattr(workers, "stop_tree", Mock())
    clock = [0]
    monkeypatch.setattr(workers.time, "monotonic", lambda: clock[0])
    def wait(delay):
        if delay == 0.2:
            clock[0] += 20
        else:
            supervisor.stop()
    monkeypatch.setattr(supervisor.wake, "wait", wait)
    supervisor._run()


def _child(code=None):
    child = Mock(pid=123, stdout=io.BytesIO(), returncode=code)
    child.poll.return_value = code
    return child


@pytest.mark.parametrize("stop_error", [workers.psutil.TimeoutExpired(3, pid=123),
                                         workers.psutil.AccessDenied(pid=123)])
def test_supervisor_cleanup_failure_still_respawns(cfg, monkeypatch, caplog, stop_error):
    supervisor = workers.ChildSupervisor(["py"], cfg.project_dir, None, cfg.log_dir / "c.log")
    first, second = _child(1), _child()
    job = Mock()
    job.spawn.side_effect = [first, second]
    monkeypatch.setattr(workers, "JobObject", lambda: job)
    monkeypatch.setattr(workers.psutil, "Process", lambda pid: Mock(create_time=lambda: 100))
    kill = Mock(side_effect=stop_error)
    monkeypatch.setattr(workers, "stop_tree", kill)
    delays = []
    monkeypatch.setattr(supervisor, "_sleep", lambda delay: delays.append(delay))
    ready = threading.Event()
    second.poll.side_effect = lambda: ready.set() or None
    supervisor.start()
    try:
        assert ready.wait(3)
        assert supervisor.is_alive()
        assert job.spawn.call_count == 2
        assert delays == [5]
        job.close.assert_called_once()
        assert supervisor.last_exit.reason == "exit"
    finally:
        supervisor.stop()
        supervisor.join(3)
    assert not supervisor.is_alive()
    assert job.close.call_count == 2
    assert supervisor.child is supervisor.job is supervisor.reader is supervisor.created is None
    assert "子プロセスツリーの停止失敗" in caplog.text


def test_cleanup_continues_after_each_resource_failure(cfg, monkeypatch, caplog):
    supervisor = workers.ChildSupervisor(["py"], cfg.project_dir, None, cfg.log_dir / "c.log")
    job, child, reader = Mock(), _child(), Mock()
    supervisor.job, supervisor.child, supervisor.reader = job, child, reader
    supervisor.created = 100
    monkeypatch.setattr(workers.psutil, "Process", lambda pid: Mock(create_time=lambda: 100))
    monkeypatch.setattr(workers, "stop_tree", Mock(side_effect=RuntimeError("stop")))
    job.close.side_effect = OSError("close")
    child.wait.side_effect = workers.subprocess.TimeoutExpired("py", 3)
    reader.join.side_effect = RuntimeError("join")
    supervisor._cleanup()
    job.close.assert_called_once()
    child.wait.assert_called_once_with(timeout=3)
    reader.join.assert_called_once_with(timeout=3)
    assert supervisor.child is supervisor.job is supervisor.reader is supervisor.created is None
    assert len(caplog.records) == 4
    supervisor._cleanup()  # Idempotent after failures.
    assert len(caplog.records) == 4


@pytest.mark.parametrize("stop_on_error", [False, True])
def test_supervisor_unexpected_idle_failure_recovers(cfg, monkeypatch, stop_on_error):
    supervisor = workers.ChildSupervisor(["py"], cfg.project_dir, None, cfg.log_dir / "c.log")
    _, job = _fake_spawn(monkeypatch, supervisor)
    original_idle = supervisor._idle
    def fail_once():
        monkeypatch.setattr(supervisor, "_idle", original_idle)
        if stop_on_error:
            supervisor.stop()
        raise RuntimeError("idle failed")
    monkeypatch.setattr(supervisor, "_idle", fail_once)
    delay = Mock(return_value=0)
    monkeypatch.setattr(workers.Backoff, "next", delay)
    monkeypatch.setattr(supervisor.wake, "wait", lambda seconds: supervisor.stop())
    supervisor.start()
    supervisor.join(3)
    try:
        assert not supervisor.is_alive()
        assert supervisor.last_exit.reason == "error"
        assert supervisor.last_exit.detail == "idle failed"
        assert job.spawn.call_count == (0 if stop_on_error else 1)
        assert delay.call_count == (0 if stop_on_error else 1)
        assert supervisor.state == ("error" if stop_on_error else "running")
    finally:
        supervisor.stop()
        supervisor.join(3)


@pytest.mark.parametrize("reason", ["exit", "stale", "health", "spawn_error"])
def test_supervisor_exit_info_reasons(cfg, monkeypatch, reason):
    infos = []
    def report(state, detail, info=None):
        infos.append((state, detail, info))
    kwargs = {"stale": {"stale_seconds": 30},
              "health": {"health": Mock(return_value=False), "grace": 0}}.get(reason, {})
    supervisor = workers.ChildSupervisor(["py"], cfg.project_dir, None, cfg.log_dir / "c.log",
                                         report=report, **kwargs)
    if reason == "spawn_error":
        job = Mock()
        job.spawn.side_effect = OSError("spawn failed")
        _run_supervisor_once(monkeypatch, supervisor, job=job)
    else:
        child = _child(3 if reason == "exit" else None)
        if reason == "exit":
            # Exit only after one tick so that uptime is measurable.
            child.poll.side_effect = [None, 3]
        _run_supervisor_once(monkeypatch, supervisor, child)
    errors = [(d, i) for s, d, i in infos if s == "error"]
    assert len(errors) == 1
    detail, info = errors[0]
    assert isinstance(info, workers.ExitInfo) and info.reason == reason
    assert info.detail == detail and supervisor.last_exit is info
    assert all(i is None for s, d, i in infos if s != "error")
    if reason == "exit":
        assert info.returncode == 3 and info.uptime == 20 and "code 3" in detail
    elif reason == "spawn_error":
        assert info.returncode is None and info.uptime == 0.0 and detail == "spawn failed"
    else:
        assert info.returncode is None and info.uptime > 0


def test_supervisor_report_forms_are_backward_compatible(cfg, monkeypatch):
    positional, keyword = [], []
    two_args = workers.ChildSupervisor(["py"], cfg.project_dir, None, cfg.log_dir / "a.log",
                                       report=lambda *args: positional.append(args))
    _run_supervisor_once(monkeypatch, two_args, _child(1))
    assert positional and all(len(args) == 2 for args in positional)
    assert ("error", "child が終了しました (code 1)") in positional
    def var_kw(state, detail, **kwargs):
        keyword.append(kwargs)
    with_kwargs = workers.ChildSupervisor(["py"], cfg.project_dir, None, cfg.log_dir / "b.log",
                                          report=var_kw)
    _run_supervisor_once(monkeypatch, with_kwargs, _child(1))
    assert keyword[-1]["info"].reason == "exit" and keyword[-1]["info"].returncode == 1
    # Default (no hook) still forwards (state, detail) to the context.
    default = workers.ChildSupervisor(["py"], cfg.project_dir, None, cfg.log_dir / "c.log")
    default.ctx = Mock()
    _run_supervisor_once(monkeypatch, default, _child(1))
    default.ctx.set_state.assert_called_with("error", "child が終了しました (code 1)")
    assert default.last_exit.reason == "exit"


def test_supervisor_report_hook_exception_is_contained(cfg, monkeypatch):
    supervisor = workers.ChildSupervisor(["py"], cfg.project_dir, None, cfg.log_dir / "c.log",
                                         report=Mock(side_effect=RuntimeError("hook")))
    _run_supervisor_once(monkeypatch, supervisor, _child(2))
    assert supervisor.last_exit.reason == "exit"


def test_thread_worker_report_hook(monkeypatch):
    monkeypatch.setattr(workers.Backoff, "next", lambda self, uptime: 0)
    calls = []
    target = Mock(side_effect=[ValueError("boom"), None])
    worker = workers.ThreadWorker(target, report=lambda state, detail, info=None:
                                  calls.append((state, detail, info)))
    worker.start(Mock())
    worker.join(2)
    assert not worker.is_alive() and target.call_count == 2
    (state, detail, info), = calls
    assert (state, detail) == ("error", "boom")
    assert info.reason == "exception" and info.returncode is None and info.detail == "boom"
    assert worker.last_exit is info
    worker.ctx.set_state.assert_not_called()


def test_thread_worker_two_arg_report_and_default(monkeypatch):
    monkeypatch.setattr(workers.Backoff, "next", lambda self, uptime: 0)
    calls = []
    worker = workers.ThreadWorker(Mock(side_effect=[ValueError("x"), None]),
                                  report=lambda *args: calls.append(args))
    worker.start(Mock())
    worker.join(2)
    assert calls == [("error", "x")]
    ctx = Mock()
    default = workers.ThreadWorker(Mock(side_effect=[ValueError("y"), None]))
    default.start(ctx)
    default.join(2)
    ctx.set_state.assert_called_once_with("error", "y")


def test_thread_worker_report_exception_does_not_kill_thread(monkeypatch):
    monkeypatch.setattr(workers.Backoff, "next", lambda self, uptime: 0)
    target = Mock(side_effect=[ValueError("x"), None])
    worker = workers.ThreadWorker(target, report=Mock(side_effect=RuntimeError("hook")))
    worker.start(Mock())
    worker.join(2)
    assert target.call_count == 2 and not worker.is_alive()


def test_shared_stop_event_stops_workers_promptly(cfg):
    stop = threading.Event()
    worker = workers.ThreadWorker(lambda event, ctx: event.wait(), stop_event=stop)
    assert worker.stopping is stop
    supervisor = workers.ChildSupervisor(["py"], cfg.project_dir, None, cfg.log_dir / "c.log",
                                         stop_event=stop)
    supervisor.pause()  # idle: never spawns
    worker.start(WorkerContext())
    supervisor.start(WorkerContext())
    try:
        threading.Event().wait(0.3)
        stop.set()  # set from outside, not via worker.stop()
        worker.join(2)
        supervisor.join(2)
        assert not worker.is_alive() and not supervisor.is_alive()
    finally:
        worker.stop()
        supervisor.stop()
        worker.join(2)
        supervisor.join(2)


def test_remove_worker_without_wait_is_joined_on_exit(cfg):
    app = TrayApp(cfg)
    worker = Mock()
    worker.is_alive.return_value = False
    app.workers.append(worker)
    app.remove_worker(worker, wait=False)
    worker.stop.assert_called_once()
    worker.join.assert_not_called()
    assert app.workers == []
    app._stop_workers(Mock())
    worker.join.assert_called_once()


def test_remove_worker_without_wait_stuck_counts_on_exit(cfg, monkeypatch):
    app = TrayApp(cfg)
    worker = Mock()
    worker.is_alive.return_value = True
    app.remove_worker(worker, wait=False)
    monkeypatch.setattr(app_module.logging, "shutdown", Mock())
    exit_mock = Mock(side_effect=SystemExit(1))
    monkeypatch.setattr(app_module.os, "_exit", exit_mock)
    with pytest.raises(SystemExit):
        app._stop_workers(Mock())
    exit_mock.assert_called_once_with(1)


def test_on_start_runs_before_workers(cfg, monkeypatch):
    write, remove = mock_lifecycle(monkeypatch)
    order = []
    app = TrayApp(cfg, on_start=lambda a: order.append(("on_start", a, write.called)))
    icon = Mock()
    icon.run.side_effect = lambda **kwargs: app.stop()
    monkeypatch.setattr(app, "_make_icon", lambda: order.append("icon") or icon)
    worker = Mock()
    worker.is_alive.return_value = False
    worker.start.side_effect = lambda ctx: order.append("start")
    assert app.run(worker) == 0
    assert order == [("on_start", app, True), "start", "icon"]


def test_on_start_failure_aborts_run(cfg, monkeypatch):
    write, remove = mock_lifecycle(monkeypatch)
    app = TrayApp(cfg, on_start=Mock(side_effect=RuntimeError("migrate failed")))
    make_icon = Mock()
    monkeypatch.setattr(app, "_make_icon", make_icon)
    worker = Mock()
    assert app.run(worker) == 1
    worker.start.assert_not_called()
    make_icon.assert_not_called()
    remove.assert_called_once_with(cfg.pid_path)


def test_on_start_not_called_when_already_running(cfg, monkeypatch):
    mock_lifecycle(monkeypatch)
    monkeypatch.setattr(app_module, "SingleInstance", Mock(side_effect=app_module.AlreadyRunning()))
    on_start = Mock()
    assert TrayApp(cfg, on_start=on_start).run() == 0
    on_start.assert_not_called()


def test_icon_image_uses_app_icon_with_state_badge(tmp_path):
    from PIL import Image
    path = tmp_path / "app.png"
    Image.new("RGBA", (128, 128), (10, 20, 30, 255)).save(path)
    app_module.icon_image.cache_clear()
    image = app_module.icon_image(Color.ERROR, "A", str(path))
    assert image.size == (64, 64)
    assert image.getpixel((8, 8))[:3] == (10, 20, 30)  # アプリアイコンの絵柄
    assert image.getpixel((49, 49))[:3] != (10, 20, 30)  # 右下の状態バッジ
    # 画像が読めなければ letter アイコンへフォールバックする
    fallback = app_module.icon_image(Color.ERROR, "A", str(tmp_path / "missing.png"))
    assert fallback.getpixel((32, 2))[3] == 0 and fallback.getpixel((32, 32))[3] > 0
