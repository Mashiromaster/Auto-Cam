"""One live producer, a latest-frame slot, and cooperative priority for camera commands."""
from __future__ import annotations

import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass


@dataclass(frozen=True)
class PreviewFrame:
    sequence: int
    data: bytes
    monotonic: float
    captured_at: float


class PreviewBusyError(RuntimeError):
    pass


class PreviewStream:
    def __init__(self, source):
        self.source = source
        self.condition = threading.Condition()
        self.frame = None
        self.sequence = 0
        self.arrivals = deque(maxlen=120)
        self.viewers = 0
        self.paused = 0
        self.active = False
        self.closed = False
        self.error = None
        self.stop = threading.Event()
        self.thread = None

    @contextmanager
    def subscribe(self):
        with self.condition:
            if self.closed:
                raise RuntimeError('预览服务已关闭。')
            if not self.viewers:
                self.error = None
                self.frame = None
                self.arrivals.clear()
            self.viewers += 1
            if self.thread is None:
                self.thread = threading.Thread(target=self._work, daemon=True, name='sony-live-preview')
                self.thread.start()
            self.condition.notify_all()
        try:
            yield self
        finally:
            with self.condition:
                self.viewers -= 1
                if not self.viewers:
                    self.stop.set()
                self.condition.notify_all()

    def _publish(self, data):
        with self.condition:
            if self.stop.is_set():
                return
            now = time.monotonic()
            self.sequence += 1
            self.frame = PreviewFrame(self.sequence, data, now, time.time())
            self.arrivals.append(now)
            self.condition.notify_all()

    def _work(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or
                                        (self.viewers and not self.paused and not self.error))
                if self.closed:
                    return
                self.stop = threading.Event()
                self.active = True
            try:
                self.source(self.stop, self._publish)
                if not self.stop.is_set():
                    raise RuntimeError('相机预览流已结束，请重新开启预览。')
            except Exception as error:  # noqa: BLE001 -- background driver error boundary
                with self.condition:
                    if not self.stop.is_set():
                        self.error = str(error)
            finally:
                with self.condition:
                    self.active = False
                    self.condition.notify_all()

    @contextmanager
    def suspended(self):
        with self.condition:
            self.paused += 1
            self.stop.set()
            self.condition.notify_all()
            if not self.condition.wait_for(lambda: not self.active, timeout=5):
                self.paused -= 1
                self.condition.notify_all()
                raise PreviewBusyError('预览尚未释放 USB，请停止预览后重试。')
        try:
            yield
        finally:
            with self.condition:
                self.paused -= 1
                self.frame = None
                self.arrivals.clear()
                self.condition.notify_all()

    def latest(self, max_age=.5):
        with self.condition:
            if not self.paused and self.frame and time.monotonic() - self.frame.monotonic <= max_age:
                return self.frame
            return None

    def next_frame(self, after=0, timeout=1):
        with self.condition:
            self.condition.wait_for(lambda: self.closed or self.error or
                                    (self.frame and not self.paused and self.frame.sequence > after), timeout)
            if self.error:
                raise RuntimeError(self.error)
            if self.closed:
                raise RuntimeError('预览服务已关闭。')
            frame = self.latest()
            return frame if frame and frame.sequence > after else None

    def stats(self):
        with self.condition:
            times = self.arrivals
            fps = (len(times) - 1) / (times[-1] - times[0]) if len(times) > 1 and times[-1] > times[0] else 0
            age = (time.monotonic() - self.frame.monotonic) * 1000 if self.frame else None
            if not self.active or self.paused or age is None or age > 1000:
                fps = 0
            return {'active': self.active, 'paused': bool(self.paused), 'viewers': self.viewers,
                    'fps': round(fps, 1), 'frame_age_ms': round(age) if age is not None else None,
                    'sequence': self.sequence, 'error': self.error}

    def close(self):
        with self.condition:
            self.closed = True
            self.stop.set()
            self.condition.notify_all()
        if self.thread:
            self.thread.join(timeout=5)


class JPEGFrames:
    """Incremental framing for the camera's concatenated preview JPEGs; bounded on corrupt input."""
    def __init__(self):
        self.buffer = bytearray()

    def push(self, chunk):
        self.buffer.extend(chunk)
        if len(self.buffer) > 8 * 1024 * 1024:
            raise RuntimeError('相机返回的预览帧过大或不完整。')
        frames = []
        while True:
            start = self.buffer.find(b'\xff\xd8')
            if start < 0:
                self.buffer[:] = self.buffer[-1:]
                break
            if start:
                del self.buffer[:start]
            end = self.buffer.find(b'\xff\xd9', 2)
            if end < 0:
                break
            frames.append(bytes(self.buffer[:end + 2]))
            del self.buffer[:end + 2]
        return frames
