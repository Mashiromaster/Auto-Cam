"""Temporarily yield the current user's camera import helper to an explicit Sony session."""
from __future__ import annotations

import os
import plistlib
import signal
import subprocess
import sys
import threading
from contextlib import contextmanager


def sony_camera_present() -> bool:
    if sys.platform != 'darwin':
        return False
    result = subprocess.run(['ioreg', '-a', '-r', '-c', 'IOUSBHostDevice'],
                            capture_output=True, check=False, timeout=3)
    if result.returncode:
        return False
    try:
        devices = plistlib.loads(result.stdout)
    except (ValueError, plistlib.InvalidFileException):
        return False
    return any(d.get('idVendor') == 0x054c and str(d.get('USB Product Name', '')).startswith(
        ('ILCE-', 'ILME-', 'DSC-', 'ZV-', 'ILX-')) for d in devices)


def release_import_helpers():
    result = subprocess.run(['ps', '-axo', 'pid=,uid=,comm='], capture_output=True,
                            text=True, check=False, timeout=3)
    for line in result.stdout.splitlines():
        fields = line.strip().split(None, 2)
        if len(fields) != 3:
            continue
        pid, uid, command = fields
        if int(uid) != os.getuid() or command.rsplit('/', 1)[-1] not in ('ptpcamerad', 'PTPCamera'):
            continue
        try:
            os.kill(int(pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


@contextmanager
def camera_access(enabled: bool):
    if not enabled or not sony_camera_present():
        yield
        return
    stopped = threading.Event()
    release_import_helpers()

    def keep_available():
        while not stopped.wait(.15):
            release_import_helpers()
    thread = threading.Thread(target=keep_available, daemon=True, name='sony-ptp-access')
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join(timeout=4)
