import asyncio
import io
import json
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from sony_agent.guidance import GuidanceService, GuideBusy, GuideRateLimited, GuideSettings, parse_advice
from sony_agent.library import Library

ADVICE = {
    'summary': '向右微移，让主体落在左侧三分线。',
    'live_observation': '当前主体居中，右侧留白较少。',
    'reference_observation': '示例主体偏左，右侧留白较多。',
    'confidence': .85,
    'actions': [{'type': 'translate_right', 'reason': '调整主体在画面中的位置。', 'strength': 'small'}],
    'subject_box': {'x': .4, 'y': .2, 'width': .2, 'height': .6},
    'target_box': {'x': .23, 'y': .2, 'width': .2, 'height': .6},
    'exposure_tips': ['保留当前曝光，先调整构图。'],
    'light_tips': [],
}


def test_advice_accepts_fenced_json_but_rejects_invalid_directions_and_boxes():
    assert parse_advice('```json\n' + json.dumps(ADVICE) + '\n```').actions[0].type == 'translate_right'
    for patch in [{'confidence': float('nan')},
                  {'actions': [{'type': 'run_shell', 'reason': 'bad', 'strength': 'small'}]},
                  {'target_box': {'x': .9, 'y': 0, 'width': .4, 'height': .5}}]:
        with pytest.raises(ValueError):
            parse_advice(json.dumps({**ADVICE, **patch}))
    with pytest.raises(ValueError):
        parse_advice('not JSON')


def test_guidance_allows_one_second_analysis_interval():
    assert GuideSettings(interval_s=1).interval_s == 1


class ModelBoundary:
    def __init__(self, gate=None):
        self.gate = gate
        self.inputs = []
        self.model = 'deepseek-flash'
        self.provider = 'deepseek-account'
        self.api_key = None
        self.active = False

    async def ask(self, prompt, _callback, images=None, **kwargs):
        self.inputs.append((prompt, images, kwargs))
        self.active = True
        try:
            if self.gate:
                await self.gate.wait()
            return {'ok': True, 'response': json.dumps(ADVICE), 'tools': []}
        finally:
            self.active = False

    async def close(self):
        if self.gate and self.active:
            self.gate.set()


def make_service(tmp_path, boundary):
    library = Library(tmp_path / 'data')
    source = tmp_path / 'example.jpg'
    Image.new('RGB', (400, 600), '#937c63').save(source)
    reference = library.add(source, kind='reference')
    payload = io.BytesIO()
    Image.new('RGB', (640, 360), '#3d566c').save(payload, 'JPEG')

    async def snapshot():
        return payload.getvalue(), time.time()

    owner = SimpleNamespace(model='deepseek-flash', provider='deepseek-account', api_key=None)
    return GuidanceService(library, boundary, owner, snapshot), reference


def test_analysis_passes_two_real_images_and_keeps_reference_selection(tmp_path):
    async def check():
        boundary = ModelBoundary()
        service, ref = make_service(tmp_path, boundary)
        await service.update({'enabled': True, 'reference_id': ref['id'], 'intent': '干净留白'})
        await service.start()
        await service.task
        result = service.status()
        assert result['analysis']['status'] == 'completed'
        assert result['analysis']['advice']['actions'][0]['type'] == 'translate_right'
        assert result['analysis']['reference_id'] == ref['id']
        assert len(boundary.inputs[0][1]) == 2
        assert boundary.inputs[0][1][0] != boundary.inputs[0][1][1]
        assert boundary.inputs[0][2]['fresh'] is True
        assert service.library.state('guidance_settings')['reference_id'] == ref['id']
        await service.close()
    asyncio.run(check())


def test_single_flight_and_disable_discard_inflight_result(tmp_path):
    async def check():
        boundary = ModelBoundary(asyncio.Event())
        service, ref = make_service(tmp_path, boundary)
        await service.update({'enabled': True, 'reference_id': ref['id']})
        await service.start()
        await asyncio.sleep(.02)
        with pytest.raises(GuideBusy):
            await service.start()
        await service.update({'enabled': False})
        assert not service.busy
        assert service.status()['analysis'].get('advice') is None
        assert not service.status()['config']['enabled']
        await service.close()
    asyncio.run(check())


def test_text_only_model_and_non_reference_inputs_never_start_inference(tmp_path):
    async def check():
        boundary = ModelBoundary()
        service, ref = make_service(tmp_path, boundary)
        await service.update({'enabled': True, 'reference_id': ref['id']})
        service.owner.model = 'deepseek-v4-pro'
        with pytest.raises(ValueError, match='视觉'):
            await service.start()
        photo = service.library.add(service.library.path_for(ref['id']))
        with pytest.raises(ValueError, match='参考'):
            await service.update({'reference_id': photo['id']})
        assert not boundary.inputs
        await service.close()
    asyncio.run(check())


def test_stopping_automatic_refresh_keeps_completed_advice_and_rate_limit(tmp_path):
    async def check():
        service, ref = make_service(tmp_path, ModelBoundary())
        await service.update({'enabled': True, 'auto': True, 'reference_id': ref['id']})
        await service.start()
        await service.task
        original = service.status()['analysis']['request_id']
        await service.update({'auto': False})
        assert service.status()['analysis']['request_id'] == original
        assert service.status()['analysis']['status'] == 'completed'
        with pytest.raises(GuideRateLimited):
            await service.start()
        await service.close()
    asyncio.run(check())


def test_reference_change_cancels_and_rejects_previous_scene_result(tmp_path):
    async def check():
        boundary = ModelBoundary(asyncio.Event())
        service, ref = make_service(tmp_path, boundary)
        other = service.library.add(service.library.path_for(ref['id']), kind='reference')
        await service.update({'enabled': True, 'reference_id': ref['id']})
        await service.start()
        await asyncio.sleep(.02)
        await service.update({'reference_id': other['id']})
        assert service.status()['config']['reference_id'] == other['id']
        assert service.status()['analysis'].get('advice') is None
        assert not service.busy
        await service.close()
    asyncio.run(check())


def test_failed_analysis_disables_automatic_retries(tmp_path):
    async def check():
        boundary = ModelBoundary()

        async def invalid(*_args, **_kwargs):
            return {'ok': True, 'response': 'invalid output', 'tools': []}

        boundary.ask = invalid
        service, ref = make_service(tmp_path, boundary)
        await service.update({'enabled': True, 'auto': True, 'reference_id': ref['id']})
        await service.start()
        await service.task
        assert service.status()['analysis']['status'] == 'failed'
        assert not service.status()['config']['auto']
        assert service.library.state('guidance_settings')['auto'] is False
        await service.close()
    asyncio.run(check())
