from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from PIL import Image

from .imaging import analyze, open_rgb


class Library:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.media = self.root / 'media'
        self.media.mkdir(exist_ok=True)
        self.db = self.root / 'library.sqlite3'
        with self.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS photos (
                id TEXT PRIMARY KEY, filename TEXT, kind TEXT, created TEXT, metadata TEXT,
                rating INTEGER DEFAULT 0, selected INTEGER DEFAULT 0, parent_id TEXT);
                CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT);''')

    def connect(self):
        db = sqlite3.connect(self.db, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _decode(row) -> dict:
        item = dict(row)
        item['metadata'] = json.loads(item['metadata'])
        item['url'] = '/api/media/' + item['filename']
        item['thumb_url'] = '/api/media/' + item['id'] + '-thumb.jpg'
        item['selected'] = bool(item['selected'])
        return item

    def add(self, source: Path, kind='capture', parent_id=None, extra=None) -> dict:
        photo_id = uuid4().hex
        suffix = source.suffix.lower()
        destination = self.media / f'{photo_id}{suffix}'
        shutil.copy2(source, destination)
        try:
            metadata = analyze(destination)
            image = open_rgb(destination)
            image.thumbnail((480, 320))
            image.save(self.media / f'{photo_id}-thumb.jpg', quality=85)
        except (OSError, ValueError, Image.DecompressionBombError):
            if suffix not in ('.arw', '.raw', '.dng', '.hif', '.heif', '.heic'):
                destination.unlink(missing_ok=True)
                raise
            metadata = {'raw': True, 'format': suffix[1:].upper(),
                        'note': '原文件已归档，网页分析使用配对 JPEG；可下载原片。'}
        metadata.update(extra or {})
        with self.connect() as db:
            db.execute('INSERT INTO photos (id,filename,kind,created,metadata,parent_id) VALUES (?,?,?,?,?,?)',
                       (photo_id, destination.name, kind, datetime.now(UTC).isoformat(),
                        json.dumps(metadata, ensure_ascii=False), parent_id))
        return self.get(photo_id)

    def get(self, photo_id: str) -> dict:
        with self.connect() as db:
            row = db.execute('SELECT * FROM photos WHERE id=?', (photo_id,)).fetchone()
        if row is None:
            raise KeyError('照片不存在。')
        return self._decode(row)

    def list(self, kind: str | None = None, limit: int = 100) -> list:
        with self.connect() as db:
            if kind:
                rows = db.execute('SELECT * FROM photos WHERE kind=? ORDER BY created DESC LIMIT ?',
                                  (kind, limit)).fetchall()
            else:
                rows = db.execute("SELECT * FROM photos WHERE kind!='reference' ORDER BY created DESC LIMIT ?",
                                  (limit,)).fetchall()
        return [self._decode(row) for row in rows]

    def media_path(self, filename: str) -> Path:
        path = (self.media / filename).resolve()
        if path.parent != self.media or not path.is_file():
            raise KeyError('文件不存在。')
        return path

    def path_for(self, photo_id: str) -> Path:
        return self.media_path(self.get(photo_id)['filename'])

    def update(self, photo_id: str, rating: int | None = None, selected: bool | None = None):
        self.get(photo_id)
        with self.connect() as db:
            if rating is not None:
                if not 0 <= rating <= 5:
                    raise ValueError('评分范围为 0–5。')
                db.execute('UPDATE photos SET rating=? WHERE id=?', (rating, photo_id))
            if selected is not None:
                db.execute('UPDATE photos SET selected=? WHERE id=?', (int(selected), photo_id))
        return self.get(photo_id)

    def state(self, key: str, default=None):
        with self.connect() as db:
            row = db.execute('SELECT value FROM state WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def save_state(self, key: str, value):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO state VALUES (?,?)', (key, json.dumps(value, ensure_ascii=False)))
        return value
