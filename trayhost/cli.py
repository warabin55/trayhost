"""Unicode-safe operational commands; all process selection is fail-closed."""
import argparse
from collections import deque
from datetime import datetime
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import psutil
from . import __version__, config, pidfile, tasks
from .win32 import signal_stop
from .workers import stop_tree


def check(cfg):
    if not cfg.python.is_file():
        raise ValueError(f"Python がありません: {cfg.python}")
    executable = cfg.python.with_name("python.exe")
    if not executable.is_file():
        raise ValueError(f"検証用 Python がありません: {executable}")
    if cfg.script and not cfg.script.is_file():
        raise ValueError(f"スクリプトがありません: {cfg.script}")
    result = subprocess.run([str(executable), "-c",
        "import importlib,sys; [importlib.import_module(n) for n in sys.argv[1:]]",
        *cfg.required_modules], cwd=cfg.project_dir, capture_output=True, timeout=60,
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
        creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise ValueError("必要モジュールの import に失敗: " + result.stderr.decode("utf-8", errors="replace"))
    print(f"検証成功: {cfg.python}（{', '.join(cfg.required_modules)}）")


def _live(cfg):
    config.validate_id(cfg.id)
    record = pidfile.read(cfg.pid_path)
    if not record or record.app_id != cfg.id:
        return None
    return pidfile.find_live(cfg.pid_path)


def stop(cfg, timeout=15):
    config.validate_id(cfg.id)
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("timeout は0以上にしてください")
    proc = _live(cfg)
    if proc is None:
        print("停止対象なし")
        return
    identity = (proc.pid, proc.create_time())
    signal_stop(cfg.id)
    deadline = time.monotonic() + timeout
    while proc.is_running() and time.monotonic() < deadline:
        time.sleep(min(0.1, max(0, deadline - time.monotonic())))
    if proc.is_running():
        verified = _live(cfg)
        if verified is not None and (verified.pid, verified.create_time()) == identity:
            stop_tree(verified, timeout=0)
    print("停止処理完了")


def start(cfg):
    if _live(cfg):
        print("既に起動中です")
        return
    check(cfg)
    subprocess.Popen(cfg.command, cwd=cfg.project_dir, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    print("起動しました")


def install(cfg, start_now=False):
    check(cfg)
    with tempfile.TemporaryDirectory(prefix="trayhost-") as temporary:
        path = Path(temporary) / "task.xml"
        tasks.write_xml(cfg, path)
        subprocess.run(["schtasks", "/create", "/tn", cfg.task_name, "/xml", str(path), "/f"],
                       check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if start_now:
        subprocess.run(["schtasks", "/run", "/tn", cfg.task_name], check=True,
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    print("タスクを登録しました")


def uninstall(cfg):
    stop(cfg)
    if tasks.registered(cfg):
        subprocess.run(["schtasks", "/delete", "/tn", cfg.task_name, "/f"], check=True,
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        print("タスクを削除しました")
    else:
        print("タスク登録なし")


def status(cfg):
    proc = _live(cfg)
    print(f"起動中: PID {proc.pid} / {datetime.fromtimestamp(proc.create_time()).isoformat()}" if proc else "停止中")
    print("タスク登録あり" if tasks.registered(cfg) else "タスク登録なし")
    if cfg.log_path.exists():
        with cfg.log_path.open(encoding="utf-8", errors="replace") as stream:
            print("".join(deque(stream, maxlen=10)), end="")


def new(directory, app_id, name):
    config.validate_id(app_id)
    if not name.strip():
        raise ValueError("name は空にできません")
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    # JSON strings are valid TOML basic strings for these values.
    quote = lambda value: json.dumps(value, ensure_ascii=False)
    filename = f"{app_id}_tray.py"
    files = {
        "tray.toml": f'''[app]
id = {quote(app_id)}
name = {quote(name)}
letter = {quote(name[0])}

[run]
python = ".venv/Scripts/pythonw.exe"
script = {quote(filename)}
args = []
required_modules = ["trayhost", "pystray", "PIL", "psutil"]

[task]
name = {quote(name)}
watchdog_minutes = 5
''',
        filename: '''from pathlib import Path
from trayhost import TrayApp, ThreadWorker
from trayhost.config import load


def work(stop, ctx):
    ctx.set_state("running")
    while not stop.wait(1):
        pass  # ここに定期処理を書く。I/O にはタイムアウトを指定する。


if __name__ == "__main__":
    app = TrayApp(load(Path(__file__).resolve().parent))
    raise SystemExit(app.run(ThreadWorker(work)))
''',
        "requirements.txt": f"trayhost @ git+https://github.com/warabin55/trayhost.git@v{__version__}\n",
        "README.md": f"# {name}\n\nPython 3.11 以上の venv を作成し、requirements.txt をインストールしてください。\n"
                     "`python -m trayhost check` で検証後、`python -m trayhost install --start` で登録・起動します。\n"
                     "停止は `python -m trayhost stop`、削除は `python -m trayhost uninstall`。\n",
    }
    existing = [name for name in files if (directory / name).exists()]
    if existing:
        raise ValueError("既存ファイルは上書きしません: " + ", ".join(existing))
    for filename, content in files.items():
        with (directory / filename).open("x", encoding="utf-8") as stream:
            stream.write(content)
    print(f"雛形を作成しました: {directory}")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(f"引数エラー: {message}")


def _utf8_output():
    # Pipes default to the ANSI code page (cp932); callers read UTF-8.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def main(argv=None):
    _utf8_output()
    parser = Parser(description="Windows 常駐アプリの管理")
    parser.add_argument("--project", default=".", help="tray.toml のあるディレクトリ")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=Parser)
    for command in ("check", "install", "uninstall", "stop", "start", "restart", "status", "new"):
        sub = commands.add_parser(command)
        sub.add_argument("--project", default=argparse.SUPPRESS)
        if command == "install":
            sub.add_argument("--start", action="store_true")
        if command in ("stop", "restart"):
            sub.add_argument("--timeout", type=float, default=15)
        if command == "new":
            sub.add_argument("dir")
            sub.add_argument("--id", required=True)
            sub.add_argument("--name", required=True)
    try:
        args = parser.parse_args(argv)
        if args.command == "new":
            new(args.dir, args.id, args.name)
            return 0
        cfg = config.load(args.project)
        if args.command == "install":
            install(cfg, args.start)
        elif args.command in ("stop", "restart"):
            if args.command == "restart":
                check(cfg)
            stop(cfg, args.timeout)
            if args.command == "restart":
                start(cfg)
        else:
            {"check": check, "uninstall": uninstall, "start": start, "status": status}[args.command](cfg)
        return 0
    except (ValueError, OSError, subprocess.SubprocessError, psutil.Error) as exc:
        print(f"失敗: {exc}")
        return 1
