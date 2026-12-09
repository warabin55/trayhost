# trayhost v0.3.5

[![CI](https://github.com/warabin55/trayhost/actions/workflows/ci.yml/badge.svg)](https://github.com/warabin55/trayhost/actions/workflows/ci.yml)
[![Latest Release](https://img.shields.io/github/v/release/warabin55/trayhost)](https://github.com/warabin55/trayhost/releases/latest)
[![License](https://img.shields.io/github/license/warabin55/trayhost)](LICENSE)
![Platform: Windows](https://img.shields.io/badge/platform-Windows%2010%20%2F%2011-0078D6)

[日本語](README.md) | **English**

A lightweight Windows-only Python framework for building reliable system-tray resident applications (Python 3.11+, dependencies: `pystray`, `Pillow`, `psutil`).

Instead of scattering fragile PowerShell/batch scripts, ad-hoc PID checks, and duplicated tray boilerplate across projects, `trayhost` provides a single declarative `tray.toml` and a pure-Python CLI (`python -m trayhost ...`) backed by Windows primitives:

- **Single-instance locking** via Win32 Named Mutex (`SingleInstance`)
- **Graceful & fail-closed shutdown** via Win32 Named Event (`StopEvent`) + PID & process creation-time verification (never kills by command-line substring)
- **Orphan-free child process supervision** via Win32 Job Objects (`KILL_ON_JOB_CLOSE`, `CREATE_SUSPENDED` assignment) with health checks, stale-output detection, log rotation, and exponential backoff (`ChildSupervisor`)
- **Dedicated Tkinter thread** (`TkThread`) to avoid `tcl86t.dll` multi-thread panics
- **Self-healing tray icon** (periodic `NIM_ADD` re-registration after Explorer restarts or sleep/wake)
- **Windows Task Scheduler integration** via UTF-16 XML registration (logon trigger + optional watchdog repetition)

## Installation

Pin a release tag in your application's `requirements.txt`:

```text
trayhost @ git+https://github.com/warabin55/trayhost.git@v0.3.5
```

Or install directly from a Release wheel (`.whl`) in [Releases](https://github.com/warabin55/trayhost/releases/latest).

## Quickstart

```console
python -m trayhost new .\myapp --id myapp --name "My App"
```

```python
from pathlib import Path
from trayhost import TrayApp, ThreadWorker, Color
from trayhost.config import load


def work(stop, ctx):
    ctx.set_state("running")
    while not stop.wait(1):
        pass  # periodic work here


if __name__ == "__main__":
    app = TrayApp(load(Path(__file__).resolve().parent))
    raise SystemExit(app.run(ThreadWorker(work)))
```

Validate, register with Task Scheduler, and manage via CLI:

```console
python -m trayhost check --project .\myapp
python -m trayhost install --project .\myapp --start
python -m trayhost status --project .\myapp
python -m trayhost restart --project .\myapp
python -m trayhost stop --project .\myapp
python -m trayhost uninstall --project .\myapp
```

## Development & Tests

```console
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m hatchling build
```

For full API reference and design details, see [README.md](README.md) and [SPEC.md](SPEC.md).

## License

[MIT License](LICENSE)
