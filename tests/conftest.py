from unittest.mock import Mock
import os
import subprocess
import psutil
import pystray
import pytest
from pathlib import Path
import tempfile


@pytest.fixture
def tmp_path():
    # Keep test artifacts inside the repository, including temporary files.
    # Never set --basetemp to the repository (pytest may recursively delete it).
    root = Path(__file__).resolve().parents[1] / ".test-tmp"
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="trayhost-test-", dir=root) as directory:
        yield Path(directory)


@pytest.fixture(autouse=True)
def prohibit_real_side_effects(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("実プロセス起動・終了・トレイ表示は禁止です")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(psutil.Process, "kill", forbidden)
    monkeypatch.setattr(psutil.Process, "terminate", forbidden)
    monkeypatch.setattr(pystray, "Icon", Mock())
    monkeypatch.setattr(os, "_exit", forbidden)


@pytest.fixture
def cfg(tmp_path):
    from trayhost.cli import new
    from trayhost.config import load
    new(tmp_path, "test-app", "日本語アプリ")
    return load(tmp_path)
