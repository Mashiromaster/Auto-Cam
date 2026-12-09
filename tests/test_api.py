import io
import subprocess

from fastapi.testclient import TestClient
from PIL import Image

from sony_agent.app import create_app
from sony_agent.camera import Camera, CameraError


def image_bytes():
    buffer = io.BytesIO()
    Image.new('RGB', (300, 200), '#826c71').save(buffer, 'JPEG')
    return buffer.getvalue()


def test_full_demo_flow_and_upload_validation(tmp_path):
    app = create_app(tmp_path / 'data', backend='demo')
    with TestClient(app) as client:
        assert client.get('/api/status').status_code == 401
        assert client.get('/').status_code == 200
        assert client.post('/api/connect', json={}).json()['demo'] is True
        assert client.get('/api/preview').headers['content-type'] == 'image/jpeg'
        assert client.post('/api/settings', json={'changes': {'iso': '200'}}).json()['verified'] is True
        shot = client.post('/api/capture', json={}).json()['photos'][0]
        assert shot['metadata']['demo'] is True
        original = client.get(shot['url']).content
        reference = client.post('/api/references', files={'file': ('reference.jpg', image_bytes(), 'image/jpeg')})
        ref = reference.json()['photo']
        assert client.patch('/api/preferences', json={'notes': '低反差', 'reference_ids': [ref['id']]}).status_code == 200
        graded = client.post(f'/api/photos/{shot["id"]}/grade', json={'preset': 'warm_film', 'reference_id': ref['id']})
        assert graded.json()['photo']['parent_id'] == shot['id']
        assert client.get(shot['url']).content == original
        assert client.patch(f'/api/photos/{shot["id"]}', json={'rating': 5, 'selected': True}).json()['selected']
        assert client.post('/api/references', files={'file': ('x.jpg', b'not an image', 'image/jpeg')}).status_code == 400
        assert client.post('/api/settings', json={'changes': {'iso': '999999'}}).status_code == 503
        assert client.post('/api/capture', json={'count': 999}).status_code == 422
        assert client.post('/api/capture', json={}, headers={'Origin': 'https://untrusted.example'}).status_code == 403


def test_no_automatic_fake_camera(tmp_path, monkeypatch):
    camera = Camera(tmp_path, 'gphoto2')
    camera.bin = None
    try:
        camera.connect()
    except CameraError as error:
        assert error.code == 'missing_driver'
    else:
        raise AssertionError('must not create fake camera')


def test_capture_timeout_never_retries_shutter(tmp_path, monkeypatch):
    camera = Camera(tmp_path, 'gphoto2')
    camera.bin = 'gphoto2'
    camera.identity = {'model': 'test'}
    calls = []

    def timeout(command, **kwargs):
        calls.append(command)
        raise subprocess.TimeoutExpired(command, 90)

    monkeypatch.setattr(subprocess, 'run', timeout)
    monkeypatch.setattr('sony_agent.macos.sony_camera_present', lambda: False)
    monkeypatch.setattr(camera, 'settings', lambda refresh=False: {})
    try:
        camera.capture(tmp_path / 'shot')
    except CameraError as error:
        assert error.uncertain
    assert len(calls) == 1
    assert '--keep' in calls[0]
    assert calls[0].index('--keep') < calls[0].index('--capture-image-and-download')


def test_agent_capture_budget_is_enforced(tmp_path):
    app = create_app(tmp_path / 'data', backend='demo')
    with TestClient(app) as client:
        client.get('/')
        client.post('/api/connect', json={})
        app.state.agent.active = True
        app.state.agent.remaining = 0
        response = client.post('/api/capture', json={}, headers={'x-sony-agent': '1'})
        assert response.status_code == 400
        assert not app.state.library.list()


def test_uncertain_capture_blocks_another_agent_shutter(tmp_path, monkeypatch):
    app = create_app(tmp_path / 'data', backend='demo')
    calls = []

    def uncertain(_directory):
        calls.append(True)
        raise CameraError('download timed out', 'capture_uncertain', True)

    with TestClient(app) as client:
        client.get('/')
        client.post('/api/connect', json={})
        app.state.agent.active = True
        monkeypatch.setattr(app.state.camera, 'capture', uncertain)
        headers = {'x-sony-agent': '1'}
        assert client.post('/api/capture', json={}, headers=headers).status_code == 503
        assert client.post('/api/capture', json={}, headers=headers).status_code == 400
        assert len(calls) == 1


def test_stopped_agent_cannot_execute_queued_capture(tmp_path):
    app = create_app(tmp_path / 'data', backend='demo')
    with TestClient(app) as client:
        client.get('/')
        client.post('/api/connect', json={})
        assert client.post('/api/capture', json={}, headers={'x-sony-agent': '1'}).status_code == 400
        assert not app.state.library.list()


def test_stop_after_first_exposure_cancels_remaining_sequence(tmp_path, monkeypatch):
    app = create_app(tmp_path / 'data', backend='demo')
    original_capture = app.state.camera.capture
    calls = []

    def capture(directory):
        files = original_capture(directory)
        calls.append(True)
        app.state.agent.stop_capture.set()
        return files

    monkeypatch.setattr(app.state.camera, 'capture', capture)
    with TestClient(app) as client:
        client.get('/')
        client.post('/api/connect', json={})
        app.state.agent.active = True
        response = client.post('/api/capture', json={'count': 3}, headers={'x-sony-agent': '1'})
        assert response.json()['sequence_stopped']
        assert len(calls) == len(response.json()['photos']) == 1


def test_archival_failure_keeps_files_and_blocks_agent_retake(tmp_path, monkeypatch):
    app = create_app(tmp_path / 'data', backend='demo')

    def failed_archive(*_args, **_kwargs):
        raise OSError('disk unavailable')

    monkeypatch.setattr(app.state.library, 'add', failed_archive)
    with TestClient(app) as client:
        client.get('/')
        client.post('/api/connect', json={})
        app.state.agent.active = True
        headers = {'x-sony-agent': '1'}
        failed = client.post('/api/capture', json={}, headers=headers)
        assert failed.json()['code'] == 'capture_archival_failed'
        assert failed.json()['uncertain']
        assert len(list((tmp_path / 'data/captures').rglob('*.jpg'))) == 1
        assert client.post('/api/capture', json={}, headers=headers).status_code == 400


def test_guidance_api_requires_local_auth_and_explicit_enable(tmp_path):
    app = create_app(tmp_path / 'data', backend='demo')
    with TestClient(app) as client:
        assert client.get('/api/guidance').status_code == 401
        client.get('/')
        client.post('/api/connect', json={})
        ref = client.post('/api/references', files={'file': ('example.jpg', image_bytes(), 'image/jpeg')}).json()['photo']
        assert client.get('/api/guidance').json()['config']['enabled'] is False
        assert client.post('/api/guidance/analyze').status_code == 400
        config = client.patch('/api/guidance', json={'reference_id': ref['id'], 'arrows': False}).json()['config']
        assert config['reference_id'] == ref['id'] and config['arrows'] is False
        assert client.patch('/api/guidance', json={'interval_s': 0}).status_code == 400
        assert client.patch('/api/guidance', json={'enabled': True}, headers={'Origin': 'https://untrusted.example'}).status_code == 403
        assert client.post('/api/guidance/stop').json()['busy'] is False
        assert app.state.library.list() == []
