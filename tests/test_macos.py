import os
import signal
from types import SimpleNamespace

from sony_agent.macos import release_import_helpers


def test_only_current_users_exact_import_helpers_are_released(monkeypatch):
    uid = os.getuid()
    rows = (f'123 {uid} /usr/libexec/ptpcamerad\n'
            f'456 {uid + 1} /usr/libexec/ptpcamerad\n'
            f'789 {uid} /Applications/Photos.app/Contents/MacOS/Photos\n'
            f'999 {uid} /usr/libexec/unrelated\n')
    monkeypatch.setattr('sony_agent.macos.subprocess.run', lambda *a, **k: SimpleNamespace(stdout=rows))
    calls = []
    monkeypatch.setattr('sony_agent.macos.os.kill', lambda *args: calls.append(args))
    release_import_helpers()
    assert calls == [(123, signal.SIGKILL)]
