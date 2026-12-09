from __future__ import annotations

import io
import json
import math
import os
import re
import selectors
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .macos import camera_access
from .preview import JPEGFrames, PreviewBusyError, PreviewStream


class CameraError(Exception):
    def __init__(self, message: str, code: str = 'camera_error', uncertain: bool = False):
        super().__init__(message)
        self.code, self.uncertain = code, uncertain


ALIASES = {
    'iso': ['iso'], 'aperture': ['f-number', 'aperture'],
    'shutter': ['shutterspeed', 'shutterspeed2'],
    'white_balance': ['whitebalance'], 'exposure_comp': ['exposurecompensation'],
    'focus_mode': ['focusmode'], 'focus_area': ['focusarea'],
    'exposure_mode': ['expprogram', 'exposureprogram', 'autoexposuremode'],
    'image_quality': ['imagequality', 'imageformat'], 'drive_mode': ['capturemode', 'drivemode'],
    'image_size': ['imagesize'], 'jpeg_quality': ['jpegquality'],
    'transfer_size': ['pcsaveimgsize'], 'transfer_format': ['pcsaveimgformat'],
    'creative_style': ['creativeeffect', 'creativestyle'], 'color_temp': ['colortemperature'],
}


def parse_config(raw: str) -> dict:
    props, item = {}, None
    for line in raw.splitlines():
        if line.startswith('/'):
            item = {'path': line.strip(), 'choices': [], 'readonly': True}
            props[line.rsplit('/', 1)[-1].strip()] = item
        elif item is not None and ': ' in line:
            key, value = line.split(': ', 1)
            if key == 'Choice':
                item['choices'].append(value.split(' ', 1)[-1])
            elif key == 'Readonly':
                item['readonly'] = value.strip() != '0'
            elif key in ('Bottom', 'Top', 'Step'):
                item[{'Bottom': 'min', 'Top': 'max', 'Step': 'step'}[key]] = float(value)
            else:
                item[key.lower()] = value
    for canonical, aliases in ALIASES.items():
        for alias in aliases:
            if alias in props:
                props.setdefault(canonical, props[alias])
                break
    return props


def parse_summary(raw: str) -> dict:
    fields = {}
    for line in raw.splitlines():
        key, separator, value = line.strip().partition(':')
        if separator and key in ('Manufacturer', 'Model', 'Device version', 'Version', 'Serial Number'):
            fields[key] = value.strip()
    return fields


def validate_value(prop: dict, value: str) -> str:
    value = str(value)
    if prop.get('readonly', True):
        raise CameraError('当前模式下该参数只读，请检查模式转盘及镜头光圈环。', 'readonly')
    choices = prop.get('choices', [])
    if choices and value not in choices:
        raise CameraError(f'不支持的参数值：{value}；可用值：{", ".join(choices)}', 'invalid_setting')
    if prop.get('type') == 'RANGE':
        try:
            number = float(value)
            low, high, step = prop['min'], prop['max'], prop.get('step', 0)
            valid = math.isfinite(number) and low <= number <= high
            if step:
                valid = valid and abs((number - low) / step - round((number - low) / step)) < 1e-6
            if not valid:
                raise ValueError()
        except (ValueError, KeyError):
            raise CameraError('参数超出相机允许范围或步长。', 'invalid_setting') from None
    if not choices and prop.get('type') not in ('RANGE', 'TOGGLE'):
        raise CameraError('不允许写入任意文本参数。', 'invalid_setting')
    if prop.get('type') == 'TOGGLE' and value not in ('0', '1'):
        raise CameraError('开关值只能为 0 或 1。', 'invalid_setting')
    return value


def executable(name: str) -> str | None:
    return shutil.which(name) or next((str(p) for p in [Path('/opt/homebrew/bin') / name,
                                                        Path('/usr/local/bin') / name] if p.is_file()), None)


class Camera:
    """One serialization boundary for UI, preview, jobs and DSH tools. Never shell=True."""

    def __init__(self, root: Path, backend: str = 'gphoto2'):
        self.root, self.backend = root.resolve(), backend
        self.lock = threading.RLock()
        self.port = None
        self.identity = None
        self.props = {}
        self.last_error = None
        self.last_check = 0.0
        self.preview_path = self.root / 'preview.jpg'
        self.bin = executable('gphoto2')
        if backend == 'sonycam':
            self.bin = os.environ.get('SONYCAM_BIN') or executable('sonycam')
        if backend not in ('gphoto2', 'sonycam', 'demo'):
            raise ValueError('CAMERA_BACKEND must be gphoto2, sonycam, or demo')
        self.live = PreviewStream(self._preview_source)

    @contextmanager
    def control(self):
        # Stop the live USB owner BEFORE waiting for the command lock, including nested calls.
        try:
            with self.live.suspended(), self.lock:
                yield
        except PreviewBusyError as error:
            raise CameraError(str(error), 'preview_busy') from error

    def _preview_source(self, stop, publish):
        if self.backend != 'gphoto2':
            while not stop.is_set():
                if self.backend == 'demo':
                    if not self.preview_path.exists():
                        self._demo_frame(self.preview_path)
                else:
                    self._run(['liveview', str(self.preview_path)], timeout=2)
                publish(self.preview_path.read_bytes())
                stop.wait(1 / 25 if self.backend == 'demo' else .1)
            return
        if not self.bin or not self.port:
            raise CameraError('请先连接相机。', 'disconnected')
        command = [self.bin, '--port', self.port, '--quiet', '--stdout', '--capture-movie']
        # capture-movie loops over preview only; it never starts recording or releases the still shutter.
        with camera_access(True), tempfile.TemporaryFile() as errors:
            if stop.is_set():
                return
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=errors, bufsize=0, start_new_session=True,
                                       env={**os.environ, 'LC_ALL': 'C', 'LANG': 'C'})
            selector = selectors.DefaultSelector()
            selector.register(process.stdout, selectors.EVENT_READ)
            parser = JPEGFrames()
            last_frame = time.monotonic()
            first = True
            try:
                while not stop.is_set():
                    if time.monotonic() - last_frame > (8 if first else 3):
                        raise CameraError('相机预览未返回新画面，请检查 USB 后重试。', 'preview_timeout')
                    if not selector.select(.1):
                        if process.poll() is not None:
                            break
                        continue
                    chunk = os.read(process.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    frames = parser.push(chunk)
                    if frames:
                        if first:
                            from PIL import Image
                            with Image.open(io.BytesIO(frames[-1])) as image:
                                image.verify()
                        first = False
                        last_frame = time.monotonic()
                        # Drain pipe chunks promptly; a slow viewer never queues camera frames.
                        for payload in frames:
                            publish(payload)
                if not stop.is_set():
                    errors.seek(0, 2)
                    errors.seek(max(0, errors.tell() - 1400))
                    detail = errors.read().decode(errors='replace').strip()
                    raise CameraError(f'相机预览流已中断。{detail}', 'preview_ended')
            finally:
                selector.close()
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                    try:
                        process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=1)
                else:
                    process.wait()
                process.stdout.close()

    def _run(self, args: list[str], timeout: float = 20, capture: bool = False,
             binary: bool = False) -> str | bytes:
        if not self.bin:
            raise CameraError('未安装相机控制工具。请运行 ./scripts/setup.sh。', 'missing_driver')
        command = [self.bin]
        if self.backend == 'gphoto2' and self.port:
            command += ['--port', self.port]
        command += args
        try:
            with camera_access(self.backend == 'gphoto2' and '--auto-detect' not in args):
                p = subprocess.run(command, check=False, capture_output=True, text=not binary, timeout=timeout,
                                   env={**os.environ, 'LC_ALL': 'C', 'LANG': 'C'})
        except subprocess.TimeoutExpired:
            raise CameraError('相机操作超时。请检查机身与 USB；拍摄超时后不会自动重拍。',
                              'capture_uncertain' if capture else 'timeout', uncertain=capture) from None
        except OSError as error:
            raise CameraError(str(error), 'driver_unavailable') from None
        if p.returncode:
            detail = p.stderr or p.stdout
            if isinstance(detail, bytes):
                detail = detail.decode(errors='replace')
            detail = detail.strip()[-1400:]
            if 'claim' in detail.lower() or 'busy' in detail.lower():
                message = ('无法打开相机 USB 接口。请确认「PC 遥控」模式，并退出占用相机的 '
                           'Imaging Edge、照片或图像捕捉后重新连接。')
            else:
                message = '相机未响应。请保持开机，选择 USB「PC 遥控」并检查数据线。'
            self.identity = None
            self.last_error = message
            raise CameraError(f'{message}\n{detail}', 'capture_uncertain' if capture else 'connection', capture)
        return p.stdout

    def discover(self) -> list[dict]:
        with self.control():
            if self.backend == 'demo':
                return [{'model': '演示相机（非真机）', 'port': 'demo'}]
            if self.backend == 'sonycam':
                result = json.loads(self._run(['--json', 'status']))
                return [{'model': result.get('model', 'Sony'), 'port': 'sonycam', 'detail': result}]
            raw = self._run(['--auto-detect'], timeout=12)
            return [{'model': m[1].strip(), 'port': m[2]} for line in raw.splitlines()
                    if (m := re.match(r'^(.*?)\s+(usb:\S*)\s*$', line))]

    def connect(self, port: str | None = None) -> dict:
        with self.control():
            devices = self.discover()
            if not devices:
                self.identity = None
                raise CameraError('没有发现相机。请打开相机并选择 USB「远程拍摄／PC 遥控」。', 'disconnected')
            if len(devices) > 1 and not port:
                raise CameraError('发现多台相机，请指定连接端口。', 'multiple_cameras')
            device = next((d for d in devices if d['port'] == port), None) if port else devices[0]
            if not device:
                raise CameraError('所选相机端口不存在。', 'disconnected')
            self.port = device['port']
            if self.backend == 'gphoto2':
                summary = self._run(['--summary'])
                fields = parse_summary(summary)
                # Enumeration labels can be inherited from another Sony USB id. Use PTP identity.
                self.identity = {**device, 'model': fields.get('Model', device['model']),
                                 'firmware': fields.get('Device version', fields.get('Version')),
                                 'serial': fields.get('Serial Number')}
            else:
                self.identity = device
            self.last_error = None
            self.settings(refresh=True)
            return self.status()

    def status(self) -> dict:
        return {'connected': self.identity is not None, 'backend': self.backend, 'camera': self.identity,
                'driver_installed': self.bin is not None or self.backend == 'demo',
                'demo': self.backend == 'demo', 'error': self.last_error,
                'motion': {'available': False, 'reason': '尚未连接可编程云台或滑轨；可提供构图和运镜建议。'}}

    def settings(self, refresh: bool = False) -> dict:
        with self.lock:
            if self.identity and not refresh and self.props and time.monotonic() - self.last_check < 8:
                return self.props
        with self.control():
            if not self.identity:
                raise CameraError('请先连接相机。', 'disconnected')
            if not refresh and self.props and time.monotonic() - self.last_check < 8:
                return self.props
            if self.backend == 'demo':
                for key, choices, current in [('iso', ['100', '200', '400', '800', '1600'], '400'),
                                               ('aperture', ['2.8', '4', '5.6', '8'], '2.8'),
                                               ('shutter', ['1/60', '1/125', '1/250', '1/500'], '1/125'),
                                               ('white_balance', ['Auto', 'Daylight', 'Cloudy'], 'Auto')]:
                    self.props.setdefault(key, {'label': key, 'path': key, 'readonly': False,
                                               'type': 'RADIO', 'choices': choices, 'current': current})
            elif self.backend == 'sonycam':
                raw = json.loads(self._run(['--json', 'props']))
                rows = raw.get('properties', raw.get('data', raw)) if isinstance(raw, dict) else raw
                if not isinstance(rows, (dict, list)):
                    raise CameraError('sonycam 返回了未知参数格式。', 'protocol')
                iterable = rows.items() if isinstance(rows, dict) else [(p['name'], p) for p in rows]
                self.props = {k: {'path': k, 'label': k, 'readonly': not p.get('writable', False),
                                  'choices': p.get('choices', p.get('values', [])),
                                  'current': str(p.get('value', p.get('current', ''))), 'type': 'RADIO'}
                              for k, p in iterable if isinstance(p, dict)}
                for canonical, upstream in {'shutter': 'shutter_speed', 'exposure_mode': 'exposure_program',
                                            'white_balance': 'white_balance'}.items():
                    if upstream in self.props:
                        self.props[canonical] = self.props[upstream]
            else:
                self.props = parse_config(self._run(['--list-all-config']))
            self.last_check = time.monotonic()
            return self.props

    def apply(self, changes: dict[str, str]) -> dict:
        with self.control():
            props = self.settings(refresh=True)
            if not 1 <= len(changes) <= 10:
                raise CameraError('一次修改 1–10 个拍摄参数。', 'invalid_setting')
            validated = {}
            for key, value in changes.items():
                if key not in ALIASES or key not in props:
                    raise CameraError(f'当前设备没有可控制的参数：{key}', 'unsupported')
                validated[key] = validate_value(props[key], value)
            applied = {}
            try:
                for key, value in validated.items():
                    if self.backend == 'demo':
                        self.props[key]['current'] = value
                    elif self.backend == 'sonycam':
                        self._run(['--json', 'set', props[key]['path'], value])
                    else:
                        self._run(['--set-config-value', f'{props[key]["path"]}={value}'])
                    applied[key] = value
            except CameraError as error:
                raise CameraError(f'{error}；已写入：{json.dumps(applied, ensure_ascii=False)}', error.code) from error
            observed = self.settings(refresh=True)
            mismatched = {k: observed.get(k, {}).get('current') for k, v in applied.items()
                          if observed.get(k, {}).get('current') != v}
            return {'applied': applied, 'verified': not mismatched, 'mismatched': mismatched,
                    'settings': observed}

    def preview(self) -> Path:
        frame = self.live.latest()
        with self.control() if frame is None else self.lock:
            if not self.identity:
                raise CameraError('请先连接相机。', 'disconnected')
            if frame:
                temporary = self.preview_path.with_suffix('.incoming.jpg')
                temporary.write_bytes(frame.data)
                temporary.replace(self.preview_path)
                return self.preview_path
            if self.preview_path.exists() and time.time() - self.preview_path.stat().st_mtime < .1:
                return self.preview_path
            if self.backend == 'demo':
                self._demo_frame(self.preview_path)
            elif self.backend == 'sonycam':
                self._run(['liveview', str(self.preview_path)])
            else:
                # gphoto2 prefixes thumbnail filenames with thumb_; stdout avoids that naming rule.
                from PIL import Image
                payload = self._run(['--stdout', '--capture-preview'], binary=True)
                try:
                    with Image.open(io.BytesIO(payload)) as image:
                        image.verify()
                except (OSError, ValueError):
                    raise CameraError('相机返回的预览不是有效图片。不会触发快门补偿。', 'no_preview') from None
                temporary = self.preview_path.with_suffix('.incoming.jpg')
                temporary.write_bytes(payload)
                temporary.replace(self.preview_path)
            if not self.preview_path.exists() or self.preview_path.stat().st_size < 100:
                raise CameraError('相机没有返回有效预览。不会用拍照替代预览。', 'no_preview')
            return self.preview_path

    def autofocus(self) -> dict:
        with self.control():
            props = self.settings(refresh=True)
            if self.backend == 'demo':
                return {'requested': True, 'focus_confirmed': False, 'demo': True}
            if self.backend == 'sonycam':
                self._run(['focus', 'af'])
                return {'requested': True, 'focus_confirmed': True}
            prop = next((props[k] for k in ('autofocus', 'autofocusdrive') if k in props), None)
            if not prop:
                raise CameraError('此驱动未提供独立 AF 命令。可使用机身自动对焦或手动对焦。', 'unsupported')
            self._run(['--set-config', f'{prop["path"]}=1'])
            return {'requested': True, 'focus_confirmed': False,
                    'note': '驱动仅确认已提交 AF 命令，未提供对焦锁定证明。'}

    def capture(self, directory: Path) -> list[Path]:
        with self.control():
            if not self.identity:
                raise CameraError('请先连接相机。', 'disconnected')
            props = self.settings(refresh=True)
            drive = props.get('drive_mode', {}).get('current')
            if self.backend == 'gphoto2' and drive and drive != 'Single Shot':
                raise CameraError('受控单张与间隔拍摄需要「Single Shot」驱动模式，请先切换后再拍摄。',
                                  'unsupported_drive_mode')
            if props.get('shutter', {}).get('current', '').lower() in ('bulb', '0/0'):
                raise CameraError('当前为 Bulb，请先选择固定快门时间再使用受控拍摄。', 'unsupported_shutter')
            directory.mkdir(parents=True, exist_ok=False)
            if self.backend == 'demo':
                self._demo_frame(directory / 'DEMO.jpg')
            elif self.backend == 'sonycam':
                self._run(['capture', '--dir', str(directory)], timeout=90, capture=True)
            else:
                # No delete-from-card flag; gphoto2's --keep explicitly retains originals.
                self._run(['--keep', '--filename', str(directory / 'capture-%n.%C'),
                           '--capture-image-and-download'], timeout=90, capture=True)
            files = [p for p in directory.iterdir() if p.is_file() and p.stat().st_size > 0]
            if not files:
                raise CameraError('快门命令已发送，但未收到文件。请检查存储卡；不会自动重拍。',
                                  'capture_uncertain', True)
            return files

    @staticmethod
    def _demo_frame(path: Path):
        from PIL import Image, ImageDraw
        image = Image.new('RGB', (1440, 960), '#333b46')
        draw = ImageDraw.Draw(image)
        for x in range(1440):
            draw.line((x, 0, x, 960), fill=(30 + x // 20, 46 + x // 35, 68 + x // 55))
        draw.rectangle((420, 200, 1010, 840), outline='#a8b6bd', width=3)
        draw.ellipse((590, 290, 840, 540), fill='#bdc4c7')
        draw.text((40, 35), 'DEMO / SIMULATED CAMERA - NO HARDWARE CAPTURE', fill='white', font_size=24)
        image.save(path, quality=92)
