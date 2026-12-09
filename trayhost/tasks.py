"""Task Scheduler XML; no scheduler side effects until explicitly installed."""
from datetime import datetime
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
ET.register_namespace("", NS)


def current_user():
    result = subprocess.run(["whoami"], capture_output=True, text=True, check=True,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    user = result.stdout.strip()
    if not user:
        raise ValueError("現在ユーザーを取得できません")
    return user


def xml_bytes(config, user=None, now=None):
    user = user or current_user()
    def add(parent, tag, text=None, **attrs):
        element = ET.SubElement(parent, f"{{{NS}}}{tag}", attrs)
        element.text = text
        return element
    root = ET.Element(f"{{{NS}}}Task", {"version": "1.2"})
    triggers = add(root, "Triggers")
    trigger = add(triggers, "LogonTrigger")
    add(trigger, "Enabled", "true")
    add(trigger, "UserId", user)
    if config.watchdog_minutes:
        trigger = add(triggers, "TimeTrigger")
        repetition = add(trigger, "Repetition")
        add(repetition, "Interval", f"PT{config.watchdog_minutes}M")
        add(repetition, "StopAtDurationEnd", "false")
        start = datetime.now() if now is None else now
        add(trigger, "StartBoundary", start.replace(tzinfo=None).isoformat(timespec="seconds"))
        add(trigger, "Enabled", "true")
    principals = add(root, "Principals")
    principal = add(principals, "Principal", id="Author")
    add(principal, "UserId", user)
    add(principal, "LogonType", "InteractiveToken")
    add(principal, "RunLevel", "LeastPrivilege")
    settings = add(root, "Settings")
    for tag, value in (("MultipleInstancesPolicy", "IgnoreNew"),
                       ("DisallowStartIfOnBatteries", "false"),
                       ("StopIfGoingOnBatteries", "false"),
                       ("StartWhenAvailable", "true"), ("ExecutionTimeLimit", "PT0S")):
        add(settings, tag, value)
    if config.wake_to_run:
        add(settings, "WakeToRun", "true")
    restart = add(settings, "RestartOnFailure")
    add(restart, "Interval", "PT1M")
    add(restart, "Count", "999")
    actions = add(root, "Actions", Context="Author")
    action = add(actions, "Exec")
    add(action, "Command", str(config.python))
    add(action, "Arguments", subprocess.list2cmdline(config.arguments))
    add(action, "WorkingDirectory", str(config.project_dir))
    return ET.tostring(root, encoding="utf-16", xml_declaration=True)


def write_xml(config, path, user=None, now=None):
    Path(path).write_bytes(xml_bytes(config, user, now))


def registered(config):
    return subprocess.run(["schtasks", "/query", "/tn", config.task_name],
                          capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW).returncode == 0
