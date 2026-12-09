from __future__ import annotations

import io
import secrets
import threading
import time
from uuid import uuid4

from PIL import Image

MIN_FRAME_INTERVAL = 0.05


class InputSourceError(ValueError):
    pass


class BrowserInputs:
    """Track browser camera sources and retain only the newest frame from each source."""

    def __init__(self):
        self.lock = threading.Condition()
        self.sources: dict[str, dict] = {}
        self.tickets: dict[str, dict] = {}
        self.pair_codes: dict[str, float] = {}
        self.selected_id: str | None = None
        self.sequence = 0

    def register(self, name: str, kind: str) -> dict:
        if kind not in ('computer', 'phone'):
            raise InputSourceError('不支持的摄像头类型。')
        name = ' '.join(name.split())[:80]
        if not name:
            raise InputSourceError('摄像头名称不能为空。')
        source_id = f'browser:{uuid4().hex}'
        ticket = secrets.token_urlsafe(32)
        with self.lock:
            self._expire()
            self._prune_sources()
            if len(self.sources) >= 12:
                raise InputSourceError('连接的摄像头数量已达上限，请先关闭未使用的设备。')
            self.sources[source_id] = {
                'id': source_id, 'name': name, 'kind': kind, 'connected': False,
                    'frame': None, 'captured_at': 0.0, 'sequence': 0, 'created_at': time.time(),
                    'last_published_at': 0.0,
            }
            self.tickets[ticket] = {'source_id': source_id, 'expires_at': time.monotonic() + 90}
        return {'source_id': source_id, 'ticket': ticket}

    def pair(self) -> dict:
        with self.lock:
            self._expire()
            if len(self.pair_codes) >= 12:
                raise InputSourceError('待使用的配对码已达上限，请稍后再试。')
            code = f'{secrets.randbelow(1_000_000):06d}'
            while code in self.pair_codes:
                code = f'{secrets.randbelow(1_000_000):06d}'
            self.pair_codes[code] = time.monotonic() + 180
        return {'code': code, 'expires_in_s': 180}

    def claim(self, code: str) -> str:
        with self.lock:
            self._expire()
            expires_at = self.pair_codes.pop(code, None)
            if expires_at is None or expires_at < time.monotonic():
                raise InputSourceError('配对码无效或已过期，请在工作台重新生成。')
            ticket = secrets.token_urlsafe(32)
            self.tickets[ticket] = {'source_id': None, 'expires_at': time.monotonic() + 90}
            return ticket

    def connect(self, ticket: str, name: str, kind: str | None = None) -> str:
        with self.lock:
            self._expire()
            grant = self.tickets.pop(ticket, None)
            if grant is None:
                raise InputSourceError('连接凭证无效或已使用，请重新配对。')
            source_id = grant['source_id']
            if source_id is None:
                if kind != 'phone':
                    raise InputSourceError('手机连接类型无效。')
                self._prune_sources()
                if len(self.sources) >= 12:
                    raise InputSourceError('连接的摄像头数量已达上限，请先关闭未使用的设备。')
                source_id = f'browser:{uuid4().hex}'
                name = ' '.join(name.split())[:80] or '手机摄像头'
                self.sources[source_id] = {
                    'id': source_id, 'name': name, 'kind': 'phone', 'connected': False,
                    'frame': None, 'captured_at': 0.0, 'sequence': 0, 'created_at': time.time(),
                    'last_published_at': 0.0,
                }
            source = self.sources.get(source_id)
            if source is None or source['connected']:
                raise InputSourceError('摄像头连接已失效，请重新扫描或配对。')
            if source['kind'] != kind:
                raise InputSourceError('摄像头连接类型与配对信息不一致。')
            source['connected'] = True
            source['frame'] = None
            source['captured_at'] = 0.0
            source['connected_at'] = time.time()
            self.lock.notify_all()
            return source_id

    def disconnect(self, source_id: str, sony_connected: bool) -> None:
        with self.lock:
            source = self.sources.pop(source_id, None)
            if source and self.selected_id == source_id:
                self.selected_id = 'sony' if sony_connected else self._newest_source()
            self.lock.notify_all()

    def select(self, source_id: str, sony_connected: bool) -> dict:
        with self.lock:
            if source_id == 'sony':
                if not sony_connected:
                    raise InputSourceError('Sony 相机尚未连接。')
            else:
                source = self.sources.get(source_id)
                if not source or not source['connected']:
                    raise InputSourceError('所选摄像头当前未连接。')
            self.selected_id = source_id
            self.lock.notify_all()
            return self.selected(sony_connected)

    def auto_select(self, source_id: str, sony_connected: bool) -> None:
        with self.lock:
            if self.selected_id is None or (self.selected_id == 'sony' and not sony_connected):
                self.selected_id = source_id
                self.lock.notify_all()

    def selected(self, sony_connected: bool) -> dict | None:
        with self.lock:
            if self.selected_id == 'sony' and sony_connected:
                return {'id': 'sony', 'name': 'Sony 相机', 'kind': 'sony', 'connected': True}
            source = self.sources.get(self.selected_id or '')
            if source and source['connected']:
                return {k: source[k] for k in ('id', 'name', 'kind', 'connected')}
            return None

    def listing(self, sony_connected: bool) -> dict:
        with self.lock:
            sources = []
            if sony_connected:
                sources.append({'id': 'sony', 'name': 'Sony 相机', 'kind': 'sony', 'connected': True})
            sources.extend({k: source[k] for k in ('id', 'name', 'kind', 'connected')}
                           for source in self.sources.values() if source['connected'])
            if self.selected_id == 'sony' and not sony_connected:
                self.selected_id = self._newest_source()
            elif self.selected_id not in ('sony', None) and self.selected_id not in self.sources:
                self.selected_id = 'sony' if sony_connected else self._newest_source()
            elif self.selected_id not in ('sony', None):
                source = self.sources[self.selected_id]
                last_seen = source['captured_at']
                if last_seen and time.time() - last_seen > 5:
                    self.selected_id = 'sony' if sony_connected else self._newest_source(self.selected_id)
            if self.selected_id is None:
                self.selected_id = 'sony' if sony_connected else self._newest_source()
            selected = ({'id': 'sony', 'name': 'Sony 相机', 'kind': 'sony', 'connected': True}
                        if self.selected_id == 'sony' and sony_connected
                        else next((source for source in sources if source['id'] == self.selected_id), None))
            return {'sources': sources, 'selected_id': self.selected_id, 'selected': selected}

    def publish(self, source_id: str, data: bytes) -> int | None:
        if len(data) > 1_500_000 or not data.startswith(b'\xff\xd8') or not data.endswith(b'\xff\xd9'):
            raise InputSourceError('摄像头必须发送有效的 JPEG 画面（最大 1.5 MB）。')
        try:
            with Image.open(io.BytesIO(data)) as image:
                if image.format != 'JPEG' or image.width * image.height > 8_000_000 or min(image.size) < 16:
                    raise InputSourceError('摄像头画面尺寸或格式无效。')
                image.verify()
        except InputSourceError:
            raise
        except (OSError, ValueError, Image.DecompressionBombError):
            raise InputSourceError('摄像头发送的 JPEG 画面无效。') from None
        with self.lock:
            source = self.sources.get(source_id)
            if not source or not source['connected']:
                raise InputSourceError('摄像头连接已结束。')
            if self.selected_id != source_id:
                return None
            now = time.time()
            if now - source['last_published_at'] < MIN_FRAME_INTERVAL:
                raise InputSourceError('摄像头画面发送过快，请将帧率限制在每秒 20 帧以内。')
            self.sequence += 1
            source.update(frame=data, captured_at=now, sequence=self.sequence, last_published_at=now)
            self.lock.notify_all()
            return self.sequence

    def selected_frame(self, source_id: str, max_age: float = 2.0) -> dict:
        with self.lock:
            if self.selected_id != source_id:
                raise InputSourceError('画面来源已切换，请重试。')
            source = self.sources.get(source_id)
            if not source or not source['connected'] or source['frame'] is None:
                raise InputSourceError('所选摄像头尚未发送画面，请检查设备权限或连接。')
            if time.time() - source['captured_at'] > max_age:
                raise InputSourceError('所选摄像头画面已过期，请检查设备连接。')
            return {'data': source['frame'], 'captured_at': source['captured_at'],
                    'sequence': source['sequence']}

    def latest(self, source_id: str | None = None, max_age: float = 2.0) -> dict | None:
        with self.lock:
            source_id = source_id or self.selected_id
            source = self.sources.get(source_id or '')
            if (not source or not source['connected'] or source['frame'] is None
                    or time.time() - source['captured_at'] > max_age):
                return None
            return {'data': source['frame'], 'captured_at': source['captured_at'],
                    'sequence': source['sequence']}

    def next_frame(self, source_id: str, after: int, timeout: float = 1.0) -> dict | None:
        deadline = time.monotonic() + timeout
        with self.lock:
            while True:
                source = self.sources.get(source_id)
                if not source or not source['connected'] or self.selected_id != source_id:
                    return None
                frame = self.latest(source_id)
                if frame and frame['sequence'] > after:
                    return frame
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self.lock.wait(remaining)

    def is_selected(self, source_id: str) -> bool:
        with self.lock:
            return self.selected_id == source_id

    def _newest_source(self, exclude: str | None = None) -> str | None:
        connected = [source for source_id, source in self.sources.items()
                     if source['connected'] and source_id != exclude]
        return max(connected, key=lambda source: source['created_at'])['id'] if connected else None

    def _expire(self) -> None:
        now = time.monotonic()
        self.pair_codes = {code: expiry for code, expiry in self.pair_codes.items() if expiry >= now}
        expired = [ticket for ticket, grant in self.tickets.items() if grant['expires_at'] < now]
        for ticket in expired:
            source_id = self.tickets.pop(ticket)['source_id']
            if source_id:
                self.sources.pop(source_id, None)

    def _prune_sources(self) -> None:
        cutoff = time.time() - 300
        stale = [source_id for source_id, source in self.sources.items()
                 if not source['connected'] and source['created_at'] < cutoff]
        for source_id in stale:
            self.sources.pop(source_id, None)
