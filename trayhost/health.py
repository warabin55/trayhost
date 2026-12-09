import socket
import time
import urllib.request


def http_ok(url, timeout=3):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status == 200
    except (OSError, ValueError):
        return False


def port_in_use(port, host="127.0.0.1", timeout=0.5):
    """True when something accepts TCP connections (use for ChildSupervisor external=)."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_network(stop=None, host="1.1.1.1", port=443, timeout=90, interval=3):
    """Wait until an outbound TCP connection succeeds (after logon/resume).

    Returns True when reachable, False on timeout or when stop (an Event) is set.
    """
    deadline = time.monotonic() + timeout
    while True:
        if stop is not None and stop.is_set():
            return False
        if port_in_use(port, host, timeout=3):
            return True
        if time.monotonic() >= deadline:
            return False
        if stop is not None:
            if stop.wait(interval):
                return False
        else:
            time.sleep(interval)
