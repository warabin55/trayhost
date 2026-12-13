"""Validated application configuration; paths are always project-relative."""
from dataclasses import dataclass
from pathlib import Path
import re
import tomllib


def validate_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9_-]+", value):
        raise ValueError("app.id は [a-z0-9_-]+ の空でない文字列が必要です")
    return value


@dataclass(frozen=True)
class AppConfig:
    project_dir: Path
    id: str
    name: str
    letter: str
    python: Path
    module: str | None
    script: Path | None
    args: tuple[str, ...]
    required_modules: tuple[str, ...]
    task_name: str
    watchdog_minutes: int = 5
    wake_to_run: bool = False
    icon: Path | None = None  # トレイアイコンに使う画像（省略時は letter の丸アイコン）

    @property
    def log_dir(self):
        return self.project_dir / "logs"

    @property
    def log_path(self):
        return self.log_dir / f"{self.id}.log"

    @property
    def pid_path(self):
        return self.log_dir / f"{self.id}.pid"

    @property
    def arguments(self):
        return (["-m", self.module] if self.module else [str(self.script)]) + list(self.args)

    @property
    def command(self):
        return [str(self.python), *self.arguments]


def load(project_dir) -> AppConfig:
    root = Path(project_dir).resolve()
    try:
        with (root / "tray.toml").open("rb") as stream:
            data = tomllib.load(stream)
        app, run, task = data["app"], data["run"], data.get("task", {})
        if any(not isinstance(table, dict) for table in (app, run, task)):
            raise ValueError("app / run / task は TOML テーブルで指定してください")
        def string(table, key, default=None):
            value = table.get(key, default)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{key} は空でない文字列が必要です")
            return value
        app_id = validate_id(app.get("id"))
        name = string(app, "name", app_id)
        letter = string(app, "letter", name[0])
        if len(letter) != 1:
            raise ValueError("app.letter は1文字にしてください")
        icon = (root / string(app, "icon")).resolve() if "icon" in app else None
        if ("module" in run) == ("script" in run):
            raise ValueError("run.module と run.script はどちらか一方を指定してください")
        module = string(run, "module") if "module" in run else None
        script = (root / string(run, "script")).resolve() if "script" in run else None
        arrays = []
        for key in ("args", "required_modules"):
            value = run.get(key, [])
            if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
                raise ValueError(f"run.{key} は文字列の配列が必要です")
            if key == "required_modules" and any(not x.strip() for x in value):
                raise ValueError("required_modules に空文字列は使えません")
            arrays.append(tuple(value))
        minutes = task.get("watchdog_minutes", 5)
        if type(minutes) is not int or minutes < 0:
            raise ValueError("watchdog_minutes は0以上の整数が必要です")
        wake = task.get("wake_to_run", False)
        if type(wake) is not bool:
            raise ValueError("wake_to_run は true / false で指定してください")
        return AppConfig(root, app_id, name, letter,
                         (root / string(run, "python")).resolve(), module, script,
                         *arrays, string(task, "name", name), minutes, wake, icon)
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"tray.toml を読み込めません: {exc}") from exc
