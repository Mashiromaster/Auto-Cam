from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.websockets import WebSocketDisconnect

from .agent import AgentBridge, CaptureBudget
from .camera import ALIASES, Camera, CameraError
from .guidance import GuidanceService, GuideBusy, GuideRateLimited
from .imaging import PRESETS, analyze, grade, open_rgb
from .inputs import BrowserInputs, InputSourceError
from .library import Library

ROOT = Path(__file__).resolve().parent.parent


class SettingsRequest(BaseModel):
    changes: dict[str, str]


class CaptureRequest(BaseModel):
    count: int = Field(default=1, ge=1, le=5)
    interval_s: float = Field(default=0, ge=0, le=30, allow_inf_nan=False)
    intent: str = Field(default='', max_length=2000)
    input_source_id: str | None = Field(default=None, max_length=100)


class GradeRequest(BaseModel):
    preset: str = 'natural'
    strength: float = Field(default=.7, ge=0, le=1, allow_inf_nan=False)
    reference_id: str | None = None


class RatingRequest(BaseModel):
    rating: int | None = Field(default=None, ge=0, le=5)
    selected: bool | None = None


class PreferencesRequest(BaseModel):
    notes: str = Field(default='', max_length=6000)
    reference_ids: list[str] = Field(default_factory=list, max_length=12)
    default_preset: str = 'natural'


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=12000)
    include_preview: bool = False
    reference_ids: list[str] = Field(default_factory=list, max_length=4)
    photo_id: str | None = None


class JobRequest(BaseModel):
    count: int = Field(default=10, ge=2, le=120)
    interval_s: float = Field(default=10, ge=5, le=3600, allow_inf_nan=False)


class AgentConfigRequest(BaseModel):
    model: str
    provider: str | None = None
    api_key: str | None = Field(default=None, max_length=500)


class InputRegistrationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class InputSelectionRequest(BaseModel):
    source_id: str = Field(min_length=1, max_length=100)


class PairClaimRequest(BaseModel):
    code: str = Field(pattern=r'^\d{6}$')


def create_app(data_dir: Path | None = None, backend: str | None = None, port: int = 8765,
               allowed_hosts: list[str] | None = None) -> FastAPI:
    root = (data_dir or Path(os.environ.get('SONY_AGENT_DATA', str(ROOT / 'data')))).resolve()
    library = Library(root)
    token_file = root / '.token'
    if token_file.exists():
        token = token_file.read_text().strip()
    else:
        token = secrets.token_hex(32)
        fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(token)
    camera = Camera(root, backend or os.environ.get('CAMERA_BACKEND', 'gphoto2'))
    browser_inputs = BrowserInputs()
    input_selection_lock = threading.RLock()
    cookie_name = f'sony_session_{port}'
    agent = AgentBridge(ROOT, f'http://127.0.0.1:{port}', token)
    agent.config_path = root / 'model-config.json'
    if agent.config_path.exists():
        saved_config = json.loads(agent.config_path.read_text())
        agent.model = saved_config.get('model', agent.model)
        agent.provider = saved_config.get('provider', agent.provider)
        agent.api_key = saved_config.get('api_key')
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='sony-camera')
    budget = CaptureBudget()
    jobs = {}
    stop_jobs = threading.Event()

    @asynccontextmanager
    async def lifespan(app):
        yield
        stop_jobs.set()
        for job in jobs.values():
            job['cancel'].set()
        await agent.close()
        await guidance.close()
        await asyncio.to_thread(camera.live.close)
        pool.shutdown(wait=True)

    app = FastAPI(title='Sony Cam Agent', version='0.1.0', lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.camera, app.state.library, app.state.agent, app.state.token = camera, library, agent, token
    trusted_hosts = {'127.0.0.1', 'localhost', '[::1]', '::1', 'testserver'}
    extra_hosts = {host.strip() for host in (allowed_hosts or []) if host.strip()}
    extra_hosts.update(host.strip() for host in os.environ.get('SONY_AGENT_ALLOWED_HOSTS', '').split(',')
                       if host.strip())
    if any('*' in host for host in extra_hosts):
        raise ValueError('SONY_AGENT_ALLOWED_HOSTS must contain exact hostnames or IP addresses.')
    trusted_hosts.update(extra_hosts)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=sorted(trusted_hosts))

    @app.middleware('http')
    async def local_auth(request: Request, call_next):
        if request.url.path.startswith('/api/') and request.url.path != '/api/inputs/claim':
            supplied = request.headers.get('x-sony-token') or request.cookies.get(cookie_name, '')
            if not secrets.compare_digest(supplied, token):
                return JSONResponse({'error': '请从本机工作台首页重新进入。'}, status_code=401)
            origin = request.headers.get('origin')
            if origin and urlparse(origin).netloc != request.headers.get('host'):
                return JSONResponse({'error': '不接受其他网站发起的相机请求。'}, status_code=403)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.exception_handler(CameraError)
    async def camera_error(_request, error):
        return JSONResponse({'ok': False, 'error': str(error), 'code': error.code,
                             'uncertain': error.uncertain}, status_code=503)

    @app.exception_handler(KeyError)
    async def missing(_request, error):
        return JSONResponse({'ok': False, 'error': str(error)}, status_code=404)

    @app.exception_handler(ValueError)
    async def bad_value(_request, error):
        return JSONResponse({'ok': False, 'error': str(error)}, status_code=400)

    @app.exception_handler(GuideBusy)
    async def guide_busy(_request, error):
        return JSONResponse({'ok': False, 'error': str(error)}, status_code=409)

    @app.exception_handler(GuideRateLimited)
    async def guide_rate_limit(_request, error):
        return JSONResponse({'ok': False, 'error': str(error),
                             'retry_after_s': guidance.status()['retry_after_s']}, status_code=429)

    async def run_camera(fn, *args):
        return await asyncio.get_running_loop().run_in_executor(pool, fn, *args)

    def input_listing():
        with input_selection_lock:
            return browser_inputs.listing(camera.identity is not None)

    def active_input():
        return input_listing()['selected']

    def auto_select_input(source_id: str) -> None:
        with input_selection_lock:
            browser_inputs.auto_select(source_id, camera.identity is not None)

    def disconnect_input(source_id: str) -> None:
        with input_selection_lock:
            browser_inputs.disconnect(source_id, camera.identity is not None)

    def active_snapshot():
        with input_selection_lock:
            source = active_input()
            if not source:
                raise CameraError('请先连接或选择一个摄像头输入。', 'disconnected')
            if source['kind'] == 'sony':
                frame = camera.live.latest()
                if frame:
                    return frame.data, frame.captured_at, source
                with camera.control():
                    require_sony_input()
                    path = camera.preview()
                    return path.read_bytes(), time.time(), source
            try:
                frame = browser_inputs.selected_frame(source['id'])
            except InputSourceError as error:
                raise CameraError(str(error), 'preview_unavailable') from error
            return frame['data'], frame['captured_at'], source

    def require_sony_input():
        source = active_input()
        if not camera.identity or not source or source['kind'] != 'sony':
            raise CameraError('此操作需要连接并选择 Sony 相机。', 'unsupported')

    def sony_operation(operation, *args):
        with input_selection_lock, camera.control():
            require_sony_input()
            return operation(*args)

    def multipart_frame(data: bytes, sequence: int, captured_at: float) -> bytes:
        header = (f'--sonyframe\r\nContent-Type: image/jpeg\r\nContent-Length: {len(data)}\r\n'
                  f'X-Sequence: {sequence}\r\nX-Captured-At: {captured_at * 1000:.3f}\r\n\r\n')
        return header.encode() + data + b'\r\n'

    async def guide_snapshot():
        def read():
            data, captured_at, _source = active_snapshot()
            return data, captured_at
        return await run_camera(read)

    guide_bridge = AgentBridge(ROOT, f'http://127.0.0.1:{port}', token, role='guide')
    guide_bridge.config_path = agent.config_path
    guidance = GuidanceService(library, guide_bridge, agent, guide_snapshot)
    app.state.guidance = guidance

    def small_image(path: Path) -> dict:
        image = open_rgb(path)
        image.thumbnail((1024, 1024))
        buffer = io.BytesIO()
        image.save(buffer, 'JPEG', quality=80)
        return {'data': base64.b64encode(buffer.getvalue()).decode(), 'mimeType': 'image/jpeg'}

    def small_image_bytes(payload: bytes) -> dict:
        with Image.open(io.BytesIO(payload)) as source:
            image = source.convert('RGB')
            image.thumbnail((1024, 1024))
            buffer = io.BytesIO()
            image.save(buffer, 'JPEG', quality=80)
        return {'data': base64.b64encode(buffer.getvalue()).decode(), 'mimeType': 'image/jpeg'}

    @app.get('/')
    async def index(request: Request):
        response = FileResponse(Path(__file__).parent / 'static/index.html')
        response.set_cookie(cookie_name, token, httponly=True, samesite='strict',
                            secure=request.url.scheme == 'https')
        return response

    @app.get('/remote')
    async def remote_camera():
        return FileResponse(Path(__file__).parent / 'static/remote.html')

    @app.get('/favicon.ico', include_in_schema=False)
    async def favicon():
        from fastapi.responses import Response
        return Response(status_code=204)

    @app.get('/api/status')
    async def status():
        return {**camera.status(), 'agent': agent.status(), 'photos': len(library.list()),
                'preview': camera.live.stats(),
                'inputs': input_listing(),
                'references': len(library.list('reference')), 'jobs': job_list(),
                'camera_settings': {k: v for k, v in camera.props.items() if k in ALIASES}}

    @app.get('/api/inputs')
    async def list_inputs():
        return input_listing()

    @app.post('/api/inputs/register')
    async def register_input(body: InputRegistrationRequest):
        return browser_inputs.register(body.name, 'computer')

    @app.post('/api/inputs/pair')
    async def create_input_pair(request: Request):
        pair = browser_inputs.pair()
        return {**pair, 'url': str(request.base_url).rstrip('/') + '/remote'}

    pair_attempts: dict[str, list[float]] = {}

    @app.post('/api/inputs/claim')
    async def claim_input(body: PairClaimRequest, request: Request):
        nonlocal pair_attempts
        origin = request.headers.get('origin')
        expected_origin = f'{request.url.scheme}://{request.headers.get("host", "")}'
        if not origin or origin != expected_origin:
            raise HTTPException(403, '配对请求必须来自当前工作台。')
        client = request.client.host if request.client else 'unknown'
        now = time.monotonic()
        pair_attempts.update({ip: [stamp for stamp in stamps if now - stamp < 600]
                              for ip, stamps in pair_attempts.items()})
        pair_attempts = {ip: stamps for ip, stamps in pair_attempts.items() if stamps}
        attempts = [stamp for stamp in pair_attempts.get(client, []) if now - stamp < 60]
        if len(attempts) >= 8:
            pair_attempts[client] = attempts
            raise HTTPException(429, '尝试次数过多，请稍后再试。')
        attempts.append(now)
        pair_attempts[client] = attempts
        try:
            return {'ticket': browser_inputs.claim(body.code)}
        except InputSourceError as error:
            raise HTTPException(400, str(error)) from error

    @app.post('/api/inputs/select')
    async def select_input(body: InputSelectionRequest):
        try:
            def select():
                with input_selection_lock, camera.control():
                    return browser_inputs.select(body.source_id, camera.identity is not None)
            return await run_camera(select)
        except InputSourceError as error:
            raise HTTPException(400, str(error)) from error

    pending_input_sockets = 0

    @app.websocket('/api/inputs/stream')
    async def browser_input_stream(websocket: WebSocket):
        nonlocal pending_input_sockets
        origin = websocket.headers.get('origin', '')
        host = websocket.headers.get('host', '')
        scheme = 'https' if websocket.url.scheme == 'wss' else 'http'
        parsed_origin = urlparse(origin)
        if not origin or parsed_origin.netloc != host or parsed_origin.scheme != scheme:
            await websocket.close(code=1008)
            return
        if pending_input_sockets >= 12:
            await websocket.close(code=1013)
            return
        pending_input_sockets += 1
        source_id = None
        try:
            await websocket.accept()
            hello = await asyncio.wait_for(websocket.receive_json(), timeout=5)
            if hello.get('type') != 'hello':
                raise InputSourceError('摄像头连接握手无效。')
            source_id = browser_inputs.connect(str(hello.get('ticket', '')), str(hello.get('name', '')),
                                               str(hello.get('kind', '')))
            await run_camera(auto_select_input, source_id)
            await websocket.send_json({'type': 'connected', 'source_id': source_id})
            selected = None
            while True:
                active = browser_inputs.is_selected(source_id)
                if active != selected:
                    await websocket.send_json({'type': 'active', 'active': active})
                    selected = active
                try:
                    message = await asyncio.wait_for(websocket.receive(), timeout=.25)
                except TimeoutError:
                    continue
                if message['type'] == 'websocket.disconnect':
                    break
                data = message.get('bytes')
                if data and active and browser_inputs.is_selected(source_id):
                    browser_inputs.publish(source_id, data)
        except (InputSourceError, ValueError, TimeoutError, RuntimeError, WebSocketDisconnect) as error:
            try:
                await websocket.send_json({'type': 'error', 'message': str(error)})
                await websocket.close(code=1008)
            except (RuntimeError, WebSocketDisconnect):
                pass
        finally:
            if source_id:
                await run_camera(disconnect_input, source_id)
            pending_input_sockets -= 1

    @app.post('/api/connect')
    async def connect(body: dict | None = None):
        def connect_camera():
            with input_selection_lock, camera.control():
                result = camera.connect((body or {}).get('port'))
                browser_inputs.select('sony', True)
                return result
        return await run_camera(connect_camera)

    @app.post('/api/agent/config')
    async def agent_config(body: AgentConfigRequest):
        await guidance.stop()
        return await agent.configure(body.model, body.api_key, body.provider)

    @app.get('/api/guidance')
    async def guidance_status():
        return guidance.status()

    @app.patch('/api/guidance')
    async def guidance_config(body: dict):
        return await guidance.update(body)

    @app.post('/api/guidance/analyze', status_code=202)
    async def guidance_analyze():
        if not active_input():
            raise CameraError('请先连接或选择一个摄像头输入。', 'disconnected')
        return await guidance.start()

    @app.post('/api/guidance/stop')
    async def guidance_stop():
        return await guidance.stop()

    @app.get('/api/devices')
    async def devices():
        return {'devices': await run_camera(camera.discover)}

    @app.get('/api/settings')
    async def settings(refresh: bool = False):
        props = await run_camera(sony_operation, camera.settings, refresh)
        return {'settings': {k: v for k, v in props.items() if k in ALIASES}}

    @app.post('/api/settings')
    async def apply_settings(body: SettingsRequest):
        return await run_camera(sony_operation, camera.apply, body.changes)

    @app.get('/api/preview')
    async def preview():
        data, _captured_at, _source = await run_camera(active_snapshot)
        return Response(data, media_type='image/jpeg')

    @app.get('/api/preview/data')
    async def preview_data():
        data, _captured_at, source = await run_camera(active_snapshot)
        path = root / f'preview-analysis-{uuid4().hex}.jpg'
        try:
            path.write_bytes(data)
            return {'image': small_image_bytes(data), 'analysis': analyze(path),
                    'demo': source['kind'] == 'sony' and camera.backend == 'demo', 'source': source}
        finally:
            path.unlink(missing_ok=True)

    @app.get('/api/preview/stream')
    async def preview_stream(request: Request):
        source = active_input()
        if not source:
            raise CameraError('请先连接或选择一个摄像头输入。', 'disconnected')

        async def frames():
            sequence = 0
            last_source_id = None
            while not await request.is_disconnected():
                source = active_input()
                if not source:
                    await asyncio.sleep(.25)
                    continue
                if last_source_id != source['id']:
                    sequence, last_source_id = 0, source['id']
                if source['kind'] == 'sony':
                    with camera.live.subscribe():
                        while not await request.is_disconnected() and browser_inputs.is_selected('sony'):
                            try:
                                frame = await asyncio.to_thread(camera.live.next_frame, sequence, .75)
                            except RuntimeError:
                                return  # status.preview.error retains the driver error for the client.
                            if frame is None:
                                continue
                            sequence = frame.sequence
                            yield multipart_frame(frame.data, sequence, frame.captured_at)
                else:
                    while (not await request.is_disconnected()
                           and browser_inputs.is_selected(source['id'])):
                        frame = await asyncio.to_thread(browser_inputs.next_frame, source['id'], sequence, .75)
                        if frame is None:
                            continue
                        sequence = frame['sequence']
                        yield multipart_frame(frame['data'], sequence, frame['captured_at'])

        return StreamingResponse(frames(), media_type='multipart/x-mixed-replace; boundary=sonyframe',
                                 headers={'X-Accel-Buffering': 'no', 'Cache-Control': 'no-store, no-transform'})

    @app.post('/api/focus')
    async def focus():
        return await run_camera(sony_operation, camera.autofocus)

    def capture_files(count: int, interval_s: float, intent: str, from_agent: bool, turn_stop=None,
                      expected_source_id: str | None = None):
        with input_selection_lock:
            source = active_input()
        if not source:
            raise CameraError('请先连接或选择一个摄像头输入。', 'disconnected')
        expected_source_id = expected_source_id or source['id']
        if source['id'] != expected_source_id:
            raise InputSourceError('输入设备已切换，已停止拍摄。')
        if from_agent and (turn_stop is None or turn_stop.is_set()):
            raise ValueError('本轮助手已停止，不执行后续快门。')
        budget.consume(agent, count, from_agent)
        photos = []

        def capture_one(current_source):
            directory = root / 'captures' / uuid4().hex
            try:
                if current_source['kind'] == 'sony':
                    files = camera.capture(directory)
                else:
                    frame = browser_inputs.selected_frame(current_source['id'])
                    directory.mkdir(parents=True, exist_ok=False)
                    image_path = directory / 'browser-camera.jpg'
                    image_path.write_bytes(frame['data'])
                    files = [image_path]
            except CameraError as error:
                if from_agent and error.uncertain:
                    agent.capture_uncertain = True
                raise
            except InputSourceError as error:
                raise CameraError(str(error), 'preview_unavailable') from error
            try:
                for file in files:
                    photos.append(library.add(file, extra={
                        'intent': intent, 'demo': current_source['kind'] == 'sony' and camera.backend == 'demo',
                        'input_source': current_source['name'], 'input_kind': current_source['kind'],
                        'input_id': current_source['id'], 'snapshot': current_source['kind'] != 'sony',
                    }))
            except Exception as error:
                if from_agent:
                    agent.capture_uncertain = True
                raise CameraError(f'已执行曝光，但照片归档失败：{error}。原始文件保留于 {directory}；'
                                  '不要重拍以修复归档。', 'capture_archival_failed', True) from error

        if source['kind'] == 'sony':
            with input_selection_lock, camera.control():
                for index in range(count):
                    if stop_jobs.is_set() or (turn_stop is not None and turn_stop.is_set()):
                        break
                    if index:
                        wait_event = turn_stop if turn_stop is not None else stop_jobs
                        if wait_event.wait(interval_s) or stop_jobs.is_set():
                            break
                    if not browser_inputs.is_selected('sony'):
                        raise InputSourceError('输入设备已切换，已停止后续拍摄。')
                    capture_one(source)
            return photos

        for index in range(count):
            if stop_jobs.is_set() or (turn_stop is not None and turn_stop.is_set()):
                break
            if index:
                wait_event = turn_stop if turn_stop is not None else stop_jobs
                if wait_event.wait(interval_s) or stop_jobs.is_set():
                    break
            with input_selection_lock:
                current_source = active_input()
                if not current_source or current_source['id'] != expected_source_id:
                    raise InputSourceError('输入设备已切换，已停止后续快照。')
                capture_one(current_source)
        return photos

    @app.post('/api/capture')
    async def capture(body: CaptureRequest, request: Request):
        from_agent = request.headers.get('x-sony-agent') == '1'
        turn_stop = agent.stop_capture if from_agent else None
        photos = await run_camera(capture_files, body.count, body.interval_s, body.intent,
                                  from_agent, turn_stop, body.input_source_id)
        metadata = photos[0]['metadata'] if photos else {}
        source = ({'id': metadata.get('input_id'), 'name': metadata.get('input_source'),
                   'kind': metadata.get('input_kind')} if metadata else active_input())
        return {'ok': True, 'photos': photos,
                'demo': bool(source and source['kind'] == 'sony' and camera.backend == 'demo'),
                'input_source': source,
                'sequence_stopped': turn_stop.is_set() if turn_stop is not None else False}

    @app.get('/api/photos')
    async def photos(kind: str | None = None):
        return {'photos': library.list(kind)}

    @app.get('/api/media/{filename}')
    async def media(filename: str):
        return FileResponse(library.media_path(filename))

    @app.get('/api/photos/{photo_id}/review')
    async def review(photo_id: str, include_image: bool = True):
        photo = library.get(photo_id)
        result = {'photo': photo}
        if include_image and not photo['metadata'].get('raw'):
            result['image'] = small_image(library.path_for(photo_id))
        return result

    @app.patch('/api/photos/{photo_id}')
    async def rate(photo_id: str, body: RatingRequest):
        return library.update(photo_id, body.rating, body.selected)

    @app.post('/api/photos/{photo_id}/grade')
    async def grade_photo(photo_id: str, body: GradeRequest):
        source = library.path_for(photo_id)
        reference = library.path_for(body.reference_id) if body.reference_id else None
        output = root / f'graded-{uuid4().hex}.jpg'
        try:
            info = await asyncio.to_thread(grade, source, output, body.preset, body.strength, reference)
            result = library.add(output, kind='graded', parent_id=photo_id, extra=info)
        except OSError:
            raise ValueError('此文件不能直接调色，请选择 JPEG、PNG 或 WebP 照片。') from None
        finally:
            output.unlink(missing_ok=True)
        return {'photo': result}

    @app.post('/api/references')
    async def upload_reference(file: Annotated[UploadFile, File()]):
        payload = await file.read(20 * 1024 * 1024 + 1)
        if len(payload) > 20 * 1024 * 1024:
            raise HTTPException(413, '参考图最大 20 MB。')
        temporary = root / f'upload-{uuid4().hex}.jpg'
        def store_reference():
            with Image.open(io.BytesIO(payload)) as image:
                if image.format not in ('JPEG', 'PNG', 'WEBP'):
                    raise ValueError('参考图支持 JPEG、PNG 和 WebP。')
                if image.width * image.height > 40_000_000:
                    raise ValueError('参考图最大 4000 万像素。')
                image.load()
                if min(image.size) < 16:
                    raise ValueError('参考图尺寸过小。')
                from PIL import ImageOps
                ImageOps.exif_transpose(image).convert('RGB').save(temporary, quality=95)
            return {'photo': library.add(temporary, kind='reference', extra={'original_name': file.filename})}
        try:
            return await asyncio.to_thread(store_reference)
        except (OSError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise ValueError('无法读取此图片，请使用尺寸小于 4000 万像素的有效图片。') from None
        finally:
            temporary.unlink(missing_ok=True)

    @app.get('/api/styles')
    async def styles():
        return {'presets': PRESETS, 'references': library.list('reference'),
                'preferences': library.state('preferences', {'notes': '', 'reference_ids': [],
                                                             'default_preset': 'natural'}),
                'favorites': [p for p in library.list() if p['rating'] >= 4 or p['selected']]}

    @app.patch('/api/preferences')
    async def preferences(body: PreferencesRequest):
        for photo_id in body.reference_ids:
            if library.get(photo_id)['kind'] != 'reference':
                raise ValueError('偏好参考必须来自参考图库。')
        if body.default_preset not in PRESETS:
            raise ValueError('未知默认风格。')
        return library.save_state('preferences', body.model_dump())

    def job_list():
        return [{k: v for k, v in job.items() if k not in ('cancel', 'task', 'input_source_id')}
                for job in jobs.values()]

    @app.get('/api/jobs')
    async def get_jobs():
        return {'jobs': job_list()}

    @app.post('/api/jobs')
    async def start_job(body: JobRequest):
        if any(j['status'] == 'running' for j in jobs.values()):
            raise HTTPException(409, '已有间隔拍摄任务，请先结束或停止。')
        source = active_input()
        if not source:
            raise CameraError('请先连接或选择一个摄像头输入。', 'disconnected')
        job_id = uuid4().hex
        job = {'id': job_id, 'status': 'running', 'done': 0, 'total': body.count,
               'interval_s': body.interval_s, 'photos': [], 'error': None, 'cancel': threading.Event(),
               'input_source': source['name'], 'input_source_id': source['id']}
        jobs[job_id] = job

        async def execute():
            try:
                for index in range(body.count):
                    if job['cancel'].is_set() or stop_jobs.is_set():
                        break
                    if index:
                        # No blocking thread sleep: cancellation wakes the scheduler promptly.
                        deadline = time.monotonic() + body.interval_s
                        while time.monotonic() < deadline and not job['cancel'].is_set():
                            await asyncio.sleep(min(.25, max(0, deadline - time.monotonic())))
                    if job['cancel'].is_set():
                        break
                    captured = await run_camera(capture_files, 1, 0, '间隔拍摄', False, None,
                                                job['input_source_id'])
                    job['photos'].extend(p['id'] for p in captured)
                    job['done'] += 1
                job['status'] = 'cancelled' if job['cancel'].is_set() else 'completed'
            except Exception as error:  # noqa: BLE001 -- background task failure boundary
                job['status'], job['error'] = 'failed', str(error)
        job['task'] = asyncio.create_task(execute())
        return {'job': {k: v for k, v in job.items() if k not in ('cancel', 'task', 'input_source_id')}}

    @app.post('/api/jobs/{job_id}/stop')
    async def stop_job(job_id: str):
        jobs[job_id]['cancel'].set()
        return {'ok': True, 'note': '已停止后续拍摄；正在曝光或下载的照片会先收尾。'}

    @app.get('/api/chat/history')
    async def history():
        return {'messages': library.state('chat', [])}

    @app.post('/api/chat')
    async def chat(body: ChatRequest):
        if agent.active:
            raise HTTPException(409, '助手正在处理上一条消息。')
        images = []
        for photo_id in body.reference_ids:
            if library.get(photo_id)['kind'] != 'reference':
                raise ValueError('请选择参考图库中的图片。')
            images.append(small_image(library.path_for(photo_id))['data'])
        messages = library.state('chat', [])
        messages.append({'role': 'user', 'text': body.message})
        library.save_state('chat', messages[-100:])
        preferences = library.state('preferences', {})
        current_photo = library.get(body.photo_id) if body.photo_id else None
        recent_context = [{'role': m['role'], 'text': m['text'][:2000]} for m in messages[-9:-1]]
        selected_input = active_input()
        prompt = (f'{body.message}\n\n[本地摄影上下文]\n个人偏好：{json.dumps(preferences, ensure_ascii=False)}'
                  f'\n最近对话：{json.dumps(recent_context, ensure_ascii=False)}'
                  f'\n当前回看照片：{json.dumps(current_photo, ensure_ascii=False)}'
                  f'\n相机当前状态：{json.dumps(camera.status(), ensure_ascii=False)}'
                  f'\n当前画面输入：{json.dumps(selected_input, ensure_ascii=False)}'
                  '\n只有 Sony 相机输入支持相机参数、独立自动对焦和实体快门；其他摄像头拍摄指从实时画面保存快照。'
                  '\n本轮最多 3 次曝光。先读取真实状态与参数选项；没有发出拍摄请求时不要自行拍摄。'
                  '\n未连接云台时只能提供运镜建议。参考图与当前画面附件按此顺序附在消息后。')

        async def stream():
            queue = asyncio.Queue()

            async def execute():
                try:
                    if body.include_preview:
                        try:
                            payload, _captured_at, _source = await run_camera(active_snapshot)
                            images.append(small_image_bytes(payload)['data'])
                        except CameraError as error:
                            queue.put_nowait({'type': 'event', 'event': 'notice', 'text': str(error)})
                    result = await agent.ask(prompt, queue.put_nowait, images)
                    response = result.get('response') or result.get('error') or '本轮未返回有效回答。'
                    latest = library.state('chat', [])
                    latest.append({'role': 'assistant', 'text': response, 'ok': result.get('ok', False)})
                    library.save_state('chat', latest[-100:])
                    queue.put_nowait({'type': 'done', **result})
                except Exception as error:  # noqa: BLE001 -- stream must deliver a terminal error
                    queue.put_nowait({'type': 'done', 'ok': False, 'error': str(error)})
                finally:
                    queue.put_nowait(None)
            task = asyncio.create_task(execute())
            try:
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), 12)
                    except TimeoutError:
                        yield ': keepalive\n\n'
                        continue
                    if event is None:
                        break
                    yield f'data: {json.dumps(event, ensure_ascii=False)}\n\n'
            finally:
                # Keep ownership until completion even if the browser disconnects.
                if not task.done():
                    task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        return StreamingResponse(stream(), media_type='text/event-stream')

    @app.post('/api/chat/stop')
    async def stop_chat():
        await agent.close()
        return {'ok': True, 'note': 'DSH 已停止；正在进行的曝光不代表已取消，请检查照片库。'}

    app.mount('/static', StaticFiles(directory=Path(__file__).parent / 'static'), name='static')
    return app
