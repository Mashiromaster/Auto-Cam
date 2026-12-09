import io
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from sony_agent.app import create_app
from sony_agent.inputs import BrowserInputs, InputSourceError


def jpeg_bytes(color='#6482a0'):
    buffer = io.BytesIO()
    Image.new('RGB', (160, 90), color).save(buffer, 'JPEG')
    return buffer.getvalue()


def test_browser_input_ticket_is_one_time_and_frames_are_latest_only():
    inputs = BrowserInputs()
    registration = inputs.register('Laptop camera', 'computer')
    source_id = inputs.connect(registration['ticket'], 'Laptop camera', 'computer')
    inputs.select(source_id, False)
    first = jpeg_bytes('#6482a0')
    inputs.publish(source_id, first)
    old = inputs.latest()
    time.sleep(.06)
    second = jpeg_bytes('#a06482')
    inputs.publish(source_id, second)
    new = inputs.next_frame(source_id, old['sequence'], .1)
    assert new['data'] == second
    with pytest.raises(InputSourceError, match='invalid|无效|已使用'):
        inputs.connect(registration['ticket'], 'Laptop camera', 'computer')
    with pytest.raises(InputSourceError, match='JPEG'):
        inputs.publish(source_id, b'not a jpeg')


def test_phone_pair_code_can_only_be_claimed_once():
    inputs = BrowserInputs()
    code = inputs.pair()['code']
    ticket = inputs.claim(code)
    assert ticket
    with pytest.raises(InputSourceError, match='无效|过期'):
        inputs.claim(code)
    source_id = inputs.connect(ticket, 'Phone rear camera', 'phone')
    assert inputs.listing(False)['sources'][0]['id'] == source_id


def test_inputs_switch_and_fall_back_without_aliasing_sony_controls():
    inputs = BrowserInputs()
    computer_ticket = inputs.register('Laptop camera', 'computer')['ticket']
    computer_id = inputs.connect(computer_ticket, 'Laptop camera', 'computer')
    inputs.auto_select(computer_id, False)
    phone_ticket = inputs.claim(inputs.pair()['code'])
    phone_id = inputs.connect(phone_ticket, 'Phone camera', 'phone')
    assert inputs.selected(False)['id'] == computer_id
    inputs.select(phone_id, False)
    assert inputs.selected(False)['kind'] == 'phone'
    inputs.disconnect(phone_id, False)
    assert inputs.selected(False)['id'] == computer_id
    assert inputs.select('sony', True)['kind'] == 'sony'
    assert inputs.selected(True)['id'] == 'sony'


def test_browser_camera_preview_capture_and_pair_claim_api(tmp_path):
    app = create_app(tmp_path / 'data', backend='demo')
    with TestClient(app) as client:
        client.get('/')
        pair = client.post('/api/inputs/pair').json()
        claimed = client.post('/api/inputs/claim', json={'code': pair['code']},
                              headers={'Origin': 'http://testserver'})
        assert claimed.status_code == 200

        with client.websocket_connect('/api/inputs/stream', headers={'origin': 'http://testserver'}) as socket:
            socket.send_json({'type': 'hello', 'kind': 'phone', 'name': 'Phone rear camera',
                              'ticket': claimed.json()['ticket']})
            connected = socket.receive_json()
            source_id = connected['source_id']
            assert socket.receive_json() == {'type': 'active', 'active': True}
            socket.send_bytes(jpeg_bytes())
            preview = client.get('/api/preview')
            assert preview.status_code == 200
            assert preview.headers['content-type'] == 'image/jpeg'
            preview_data = client.get('/api/preview/data').json()
            assert preview_data['source']['kind'] == 'phone'
            assert preview_data['analysis']['width'] == 160
            switched = client.post('/api/capture', json={'input_source_id': 'sony'})
            assert switched.status_code == 400
            captured = client.post('/api/capture', json={})
            assert captured.status_code == 200
            photo = captured.json()['photos'][0]
            assert photo['metadata']['input_kind'] == 'phone'
            assert photo['metadata']['input_source'] == 'Phone rear camera'
            assert client.get('/api/status').json()['inputs']['selected_id'] == source_id
            assert client.get('/api/settings').json()['code'] == 'unsupported'
            assert client.post('/api/focus').json()['code'] == 'unsupported'

        assert client.get('/api/inputs').json()['sources'] == []


def test_pair_claim_rejects_cross_origin(tmp_path):
    app = create_app(tmp_path / 'data', backend='demo')
    with TestClient(app) as client:
        client.get('/')
        code = client.post('/api/inputs/pair').json()['code']
        denied = client.post('/api/inputs/claim', json={'code': code},
                             headers={'Origin': 'https://other.example'})
        assert denied.status_code == 403
