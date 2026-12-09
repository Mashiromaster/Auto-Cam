import threading
import time
from contextlib import contextmanager

import pytest

from sony_agent.camera import Camera
from sony_agent.preview import JPEGFrames, PreviewStream


def test_slow_viewer_gets_latest_frame_instead_of_backlog():
    publish_more = threading.Event()
    published = threading.Event()

    def source(stop, publish):
        publish(b'first')
        publish_more.wait(1)
        for i in range(100):
            publish(str(i).encode())
        published.set()
        stop.wait(2)

    live = PreviewStream(source)
    try:
        with live.subscribe():
            first = live.next_frame(0, 1)
            assert first.data == b'first'
            publish_more.set()
            assert published.wait(1)
            latest = live.next_frame(first.sequence, 1)
            assert latest.data == b'99'
            assert latest.sequence == 101
    finally:
        live.close()


def test_control_pauses_live_source_and_resumes_same_viewer():
    active = threading.Event()
    stopped = threading.Event()

    def source(stop, publish):
        stopped.clear()
        active.set()
        publish(b'live')
        stop.wait(2)
        active.clear()
        stopped.set()

    live = PreviewStream(source)
    try:
        with live.subscribe():
            first = live.next_frame(0, 1)
            with live.suspended():
                assert stopped.is_set()
                assert not active.is_set()
                assert live.latest() is None
                assert live.stats()['paused']
            assert live.next_frame(first.sequence, 1).data == b'live'
    finally:
        live.close()
    assert not active.is_set()


def test_source_failure_is_reported_and_not_retried_forever():
    calls = []

    def source(_stop, _publish):
        calls.append(True)
        raise RuntimeError('USB unavailable')

    live = PreviewStream(source)
    try:
        with live.subscribe():
            with pytest.raises(RuntimeError, match='USB unavailable'):
                live.next_frame(0, 1)
            assert len(calls) == 1
    finally:
        live.close()


def test_last_viewer_disconnect_releases_source():
    stopped = threading.Event()

    def source(stop, publish):
        publish(b'frame')
        stop.wait(2)
        stopped.set()

    live = PreviewStream(source)
    try:
        with live.subscribe():
            assert live.next_frame(0, 1).data == b'frame'
        assert stopped.wait(1)
        assert live.stats()['viewers'] == 0
    finally:
        live.close()


def test_jpeg_framing_handles_partial_markers_and_limits_corrupt_input():
    parser = JPEGFrames()
    assert parser.push(b'noise\xff') == []
    assert parser.push(b'\xd8one\xff') == []
    assert parser.push(b'\xd9\xff\xd8two\xff\xd9') == [b'\xff\xd8one\xff\xd9', b'\xff\xd8two\xff\xd9']
    with pytest.raises(RuntimeError):
        parser.push(b'\xff\xd8' + b'x' * (8 * 1024 * 1024))


def test_real_driver_stream_reuses_usb_and_stops_before_parameter_read(tmp_path, monkeypatch):
    # A local executable stands in for physical USB; all subprocess and framing code is real.
    import io
    import sys

    from PIL import Image

    jpeg = io.BytesIO()
    Image.new('RGB', (64, 48), '#526375').save(jpeg, 'JPEG')
    tool = tmp_path / 'gphoto2'
    arguments = tmp_path / 'args'
    tool.write_text(f'''#!{sys.executable}
import os,sys,time
from pathlib import Path
Path({str(arguments)!r}).write_text(' '.join(sys.argv[1:]))
if '--capture-movie' in sys.argv:
    while True:
        os.write(1, {jpeg.getvalue()!r})
        time.sleep(.02)
else:
    print('/main/imgsettings/iso\\nReadonly: 0\\nType: RADIO\\nCurrent: 100\\nChoice: 0 100\\nEND')
''')
    tool.chmod(0o700)

    @contextmanager
    def access(_enabled):
        yield

    monkeypatch.setattr('sony_agent.camera.camera_access', access)
    camera = Camera(tmp_path, 'gphoto2')
    camera.bin = str(tool)
    camera.identity = {'model': 'ILCE-7CM2'}
    camera.port = 'usb:test'
    try:
        with camera.live.subscribe():
            first = camera.live.next_frame(0, 2)
            second = camera.live.next_frame(first.sequence, 1)
            assert second.sequence > first.sequence
            assert camera.preview().read_bytes() == jpeg.getvalue()
            assert '--capture-movie' in arguments.read_text()
            assert 'capture-image' not in arguments.read_text()
            start = time.monotonic()
            assert camera.settings(refresh=True)['iso']['current'] == '100'
            assert time.monotonic() - start < 1.5
            # Reading settings completes, and the original subscriber receives fresh preview again.
            assert camera.live.next_frame(second.sequence, 2).data == jpeg.getvalue()
    finally:
        camera.live.close()
