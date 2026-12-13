from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import json
import subprocess
import xml.etree.ElementTree as ET
import pytest
import trayhost
from trayhost import cli, config, tasks, pidfile


def test_config_and_scaffold(cfg):
    requirements = (cfg.project_dir / "requirements.txt").read_text(encoding="utf-8")
    assert f"git+https://github.com/warabin55/trayhost.git@v{trayhost.__version__}" in requirements
    assert cfg.python.is_absolute()
    assert cfg.script.is_absolute()
    assert cfg.log_path.name == "test-app.log"
    assert cfg.task_name == "日本語アプリ"
    assert cfg.command[1] == str(cfg.script)
    before = (cfg.project_dir / "tray.toml").read_bytes()
    with pytest.raises(ValueError, match="上書き"):
        cli.new(cfg.project_dir, cfg.id, "変更")
    assert (cfg.project_dir / "tray.toml").read_bytes() == before
    compile(cfg.script.read_text(encoding="utf-8"), str(cfg.script), "exec")


@pytest.mark.parametrize("old,new", [
    ('id = "test-app"', 'id = ""'),
    ('letter = "日"', 'letter = "長い"'),
    ('watchdog_minutes = 5', 'watchdog_minutes = -1'),
    ('args = []', 'args = [1]'),
    ('args = []', 'module = "both"'),
])
def test_invalid_config(cfg, old, new):
    path = cfg.project_dir / "tray.toml"
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError):
        config.load(cfg.project_dir)


def test_xml(cfg, tmp_path):
    path = tmp_path / "task.xml"
    tasks.write_xml(cfg, path, "PC\\日本語 & user", now=datetime(2026, 10, 30, 9, 30, 0, 123456))
    assert path.read_bytes().startswith((b"\xff\xfe", b"\xfe\xff"))
    root = ET.fromstring(path.read_bytes())
    ns = {"t": tasks.NS}
    triggers = root.find("t:Triggers", ns)
    assert [child.tag for child in triggers] == [
        f"{{{tasks.NS}}}LogonTrigger", f"{{{tasks.NS}}}TimeTrigger"]
    logon = triggers.find("t:LogonTrigger", ns)
    assert [child.tag for child in logon] == [
        f"{{{tasks.NS}}}Enabled", f"{{{tasks.NS}}}UserId"]
    assert logon.find("t:Enabled", ns).text == "true"
    assert logon.find("t:Repetition", ns) is None
    timer = triggers.find("t:TimeTrigger", ns)
    assert [child.tag for child in timer] == [
        f"{{{tasks.NS}}}Repetition", f"{{{tasks.NS}}}StartBoundary", f"{{{tasks.NS}}}Enabled"]
    assert timer.find("t:StartBoundary", ns).text == "2026-10-30T09:30:00"
    assert timer.find("t:Enabled", ns).text == "true"
    assert timer.find("t:Repetition/t:Interval", ns).text == "PT5M"
    assert timer.find("t:Repetition/t:StopAtDurationEnd", ns).text == "false"
    assert timer.find("t:Repetition/t:Duration", ns) is None
    def value(tag):
        return root.find(f".//{{{tasks.NS}}}{tag}").text
    expected = {"Interval": "PT5M", "UserId": "PC\\日本語 & user",
        "LogonType": "InteractiveToken", "RunLevel": "LeastPrivilege",
        "MultipleInstancesPolicy": "IgnoreNew", "ExecutionTimeLimit": "PT0S",
        "DisallowStartIfOnBatteries": "false", "StopIfGoingOnBatteries": "false",
        "StartWhenAvailable": "true", "Count": "999", "Command": str(cfg.python),
        "WorkingDirectory": str(cfg.project_dir)}
    for key, text in expected.items():
        assert value(key) == text
    assert root.find(f".//{{{tasks.NS}}}Duration") is None
    assert root.find(f".//{{{tasks.NS}}}RestartOnFailure/{{{tasks.NS}}}Interval").text == "PT1M"
    disabled = ET.fromstring(tasks.xml_bytes(replace(cfg, watchdog_minutes=0), "user"))
    assert disabled.find(".//t:TimeTrigger", ns) is None
    assert disabled.find(".//t:Repetition", ns) is None
    assert disabled.find("t:Triggers/t:LogonTrigger/t:UserId", ns).text == "user"
    module = replace(cfg, module="myapp", script=None, args=("a b", "日本語"))
    assert '-m myapp "a b" 日本語' in tasks.xml_bytes(module, "user").decode("utf-16")


def test_xml_default_start_time(cfg, monkeypatch):
    clock = Mock()
    clock.now.return_value = datetime(2026, 10, 30, 12, 34, 56, 789123)
    monkeypatch.setattr(tasks, "datetime", clock)
    root = ET.fromstring(tasks.xml_bytes(cfg, "user"))
    assert root.find(f".//{{{tasks.NS}}}StartBoundary").text == "2026-10-30T12:34:56"
    clock.now.assert_called_once_with()


def test_install_checks_and_utf16(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "check", lambda cfg: calls.append("check"))
    monkeypatch.setattr(tasks, "current_user", lambda: "user")
    def run(argv, **kwargs):
        calls.append(argv)
        if "/xml" in argv:
            assert Path(argv[argv.index("/xml") + 1]).read_bytes().startswith(b"\xff\xfe")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess, "run", run)
    cli.install(cfg, True)
    assert calls[0] == "check"
    assert calls[1][:2] == ["schtasks", "/create"]
    assert calls[2][:2] == ["schtasks", "/run"]
    monkeypatch.setattr(cli, "check", Mock(side_effect=ValueError("bad")))
    with pytest.raises(ValueError):
        cli.install(cfg)
    assert len(calls) == 3


def test_check_imports_in_fixed_interpreter(cfg, monkeypatch):
    cfg.python.parent.mkdir(parents=True)
    cfg.python.touch()
    cfg.python.with_name("python.exe").touch()
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(subprocess, "run", run)
    cli.check(cfg)
    argv = run.call_args.args[0]
    assert argv[0] == str(cfg.python.with_name("python.exe"))
    assert argv[3:] == list(cfg.required_modules)
    run.return_value = SimpleNamespace(returncode=1, stderr=b"missing")
    with pytest.raises(ValueError, match="import"):
        cli.check(cfg)


@pytest.mark.parametrize("case", ["missing", "mismatch", "empty", "wrong_app"])
def test_stop_fail_closed(cfg, monkeypatch, case):
    kill = Mock()
    signal = Mock()
    monkeypatch.setattr(cli, "stop_tree", kill)
    monkeypatch.setattr(cli, "signal_stop", signal)
    if case != "missing":
        pidfile.write(cfg.pid_path, cfg.id)
    if case == "mismatch":
        data = json.loads(cfg.pid_path.read_text())
        data["create_time"] -= 100
        cfg.pid_path.write_text(json.dumps(data))
    if case == "wrong_app":
        pidfile.write(cfg.pid_path, "other")
    if case == "empty":
        with pytest.raises(ValueError):
            cli.stop(replace(cfg, id=""), 0)
    else:
        cli.stop(cfg, 0)
    kill.assert_not_called()
    signal.assert_not_called()


def test_stop_reverifies_original_identity(cfg, monkeypatch):
    first = Mock(pid=42)
    first.create_time.return_value = 100
    first.is_running.return_value = True
    other = Mock(pid=42)
    other.create_time.return_value = 101
    live = Mock(side_effect=[first, other])
    kill = Mock()
    monkeypatch.setattr(cli, "_live", live)
    monkeypatch.setattr(cli, "signal_stop", Mock())
    monkeypatch.setattr(cli, "stop_tree", kill)
    cli.stop(cfg, 0)
    kill.assert_not_called()
    live.side_effect = [first, first]
    cli.stop(cfg, 0)
    kill.assert_called_once_with(first, timeout=0)


def test_start_and_cli(cfg, monkeypatch):
    monkeypatch.setattr(cli, "_live", lambda cfg: None)
    check = Mock()
    monkeypatch.setattr(cli, "check", check)
    popen = Mock()
    monkeypatch.setattr(subprocess, "Popen", popen)
    cli.start(cfg)
    check.assert_called_once_with(cfg)
    assert popen.call_args.kwargs["creationflags"] == subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    monkeypatch.setattr(cli, "_live", lambda cfg: object())
    cli.start(cfg)
    assert popen.call_count == 1
    monkeypatch.setattr(cli, "check", Mock())
    assert cli.main(["check", "--project", str(cfg.project_dir)]) == 0
    assert cli.main(["--project", str(cfg.project_dir), "check"]) == 0
    assert cli.main(["nonsense"]) == 1


def test_start_check_failure_does_not_launch(cfg, monkeypatch):
    monkeypatch.setattr(cli, "_live", lambda cfg: None)
    error = ValueError("missing module")
    check = Mock(side_effect=error)
    popen = Mock()
    monkeypatch.setattr(cli, "check", check)
    monkeypatch.setattr(subprocess, "Popen", popen)
    with pytest.raises(ValueError) as exc:
        cli.start(cfg)
    assert exc.value is error
    check.assert_called_once_with(cfg)
    popen.assert_not_called()


@pytest.mark.parametrize("command", ["start", "restart"])
def test_cli_check_failure_does_not_launch_or_stop(cfg, monkeypatch, capsys, command):
    monkeypatch.setattr(cli, "_live", lambda cfg: None)
    check = Mock(side_effect=ValueError("missing module"))
    popen = Mock()
    stop = Mock()
    monkeypatch.setattr(cli, "check", check)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(cli, "stop", stop)
    assert cli.main([command, "--project", str(cfg.project_dir)]) == 1
    check.assert_called_once_with(cfg)
    popen.assert_not_called()
    stop.assert_not_called()
    assert "失敗: missing module" in capsys.readouterr().out



def test_check_child_uses_utf8(cfg, monkeypatch):
    cfg.python.parent.mkdir(parents=True)
    cfg.python.touch()
    cfg.python.with_name("python.exe").touch()
    run = Mock(return_value=SimpleNamespace(returncode=1, stderr="モジュールがありません".encode("utf-8")))
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValueError, match="モジュールがありません"):
        cli.check(cfg)
    env = run.call_args.kwargs["env"]
    assert env["PYTHONUTF8"] == "1" and env["PYTHONIOENCODING"] == "utf-8"


def test_main_reconfigures_output_to_utf8(cfg, monkeypatch):
    monkeypatch.setattr(cli, "check", Mock())
    stdout, stderr = Mock(), Mock()
    monkeypatch.setattr(cli.sys, "stdout", stdout)
    monkeypatch.setattr(cli.sys, "stderr", stderr)
    assert cli.main(["check", "--project", str(cfg.project_dir)]) == 0
    stdout.reconfigure.assert_called_once_with(encoding="utf-8", errors="replace")
    stderr.reconfigure.assert_called_once_with(encoding="utf-8", errors="replace")
    # pythonw has no console streams; reconfigure failures are ignored.
    monkeypatch.setattr(cli.sys, "stdout", None)
    monkeypatch.setattr(cli.sys, "stderr", Mock(reconfigure=Mock(side_effect=ValueError())))
    assert cli.main(["check", "--project", str(cfg.project_dir)]) == 0


def test_icon_option_is_project_relative(cfg):
    path = cfg.project_dir / "tray.toml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('letter = "日"', 'letter = "日"\nicon = "assets/icon.ico"'), encoding="utf-8")
    assert config.load(cfg.project_dir).icon == (cfg.project_dir / "assets" / "icon.ico").resolve()
    assert cfg.icon is None
