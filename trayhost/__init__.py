"""Windows tray application infrastructure."""
__version__ = "0.3.5"

from .config import AppConfig
from .colors import Color
from .workers import ThreadWorker, ChildSupervisor, WorkerContext, ExitInfo
from .app import TrayApp

__all__ = ["__version__", "AppConfig", "Color", "TrayApp", "ThreadWorker", "ChildSupervisor", "WorkerContext", "ExitInfo"]
