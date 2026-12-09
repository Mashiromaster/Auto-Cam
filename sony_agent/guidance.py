"""Read-only, cancellable dual-image photography advice through official DSH."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import time
from typing import Literal
from uuid import uuid4

from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

MOVEMENTS = Literal['translate_left', 'translate_right', 'raise', 'lower', 'move_closer', 'move_back',
                    'pan_left', 'pan_right', 'tilt_up', 'tilt_down', 'roll_cw', 'roll_ccw', 'hold']
VISION_MODELS = ('deepseek-flash', 'deepseek-v4-flash-vision-exp')
MIN_ANALYSIS_INTERVAL_S = 1


class GuideBusy(ValueError):
    pass


class GuideRateLimited(ValueError):
    pass


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class GuideSettings(StrictModel):
    enabled: bool = False
    auto: bool = False
    arrows: bool = True
    framing: bool = True
    reference_id: str | None = Field(default=None, max_length=64)
    intent: str = Field(default='', max_length=600)
    interval_s: int = Field(default=1, ge=MIN_ANALYSIS_INTERVAL_S, le=120)


class Box(StrictModel):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)

    @model_validator(mode='after')
    def inside_image(self):
        if self.x + self.width > 1.001 or self.y + self.height > 1.001:
            raise ValueError('构图框超出图片范围。')
        return self


class Movement(StrictModel):
    type: MOVEMENTS
    reason: str = Field(min_length=1, max_length=240)
    strength: Literal['small', 'medium', 'large'] = 'small'


class Advice(StrictModel):
    summary: str = Field(min_length=1, max_length=240)
    live_observation: str = Field(min_length=1, max_length=600)
    reference_observation: str = Field(min_length=1, max_length=600)
    confidence: float = Field(ge=0, le=1)
    actions: list[Movement] = Field(default_factory=list, max_length=3)
    subject_box: Box | None = None
    target_box: Box | None = None
    exposure_tips: list[str] = Field(default_factory=list, max_length=3)
    light_tips: list[str] = Field(default_factory=list, max_length=3)


def parse_advice(text: str) -> Advice:
    text = text.strip()
    fence = re.fullmatch(r'```(?:json)?\s*([\s\S]*?)\s*```', text)
    if fence:
        text = fence[1]
    try:
        if len(text) > 16000:
            raise ValueError('response too long')
        return Advice.model_validate(json.loads(text))
    except (ValueError, TypeError, ValidationError):
        raise ValueError('模型未返回有效的拍摄建议。请重新分析；不会据此显示方向箭头。') from None


def model_image(payload: bytes) -> str:
    with Image.open(io.BytesIO(payload)) as source:
        image = ImageOps.exif_transpose(source).convert('RGB')
        image.thumbnail((1024, 1024))
        out = io.BytesIO()
        image.save(out, 'JPEG', quality=82)
    return base64.b64encode(out.getvalue()).decode()


class GuidanceService:
    def __init__(self, library, bridge, owner, snapshot):
        self.library, self.bridge, self.owner, self.snapshot = library, bridge, owner, snapshot
        self.config = GuideSettings.model_validate(library.state('guidance_settings', {}))
        self.analysis = {'status': 'idle'}
        self.lock = asyncio.Lock()
        self.task = None
        self.generation = 0
        self.last_started = 0.

    @property
    def busy(self):
        return self.task is not None and not self.task.done()

    def status(self):
        return {'config': self.config.model_dump(), 'analysis': self.analysis,
                'busy': self.busy, 'model': self.owner.model,
                'vision_supported': self.owner.model in VISION_MODELS,
                'retry_after_s': max(0, round(MIN_ANALYSIS_INTERVAL_S -
                                              (time.monotonic() - self.last_started), 1))}

    def _reference(self, reference_id):
        if not reference_id:
            raise ValueError('请先添加或选择一张示例图。')
        photo = self.library.get(reference_id)
        if photo['kind'] != 'reference':
            raise ValueError('示例图片必须来自参考图库。')
        return photo

    async def _cancel(self, preserve_result=False):
        previous = self.analysis
        self.generation += 1
        task, self.task = self.task, None
        if task and not task.done():
            task.cancel()
        await self.bridge.close()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        self.analysis = previous if preserve_result and previous.get('status') == 'completed' else {'status': 'idle'}

    async def update(self, changes):
        async with self.lock:
            config = GuideSettings.model_validate({**self.config.model_dump(), **changes})
            if config.reference_id:
                self._reference(config.reference_id)
            invalidates = (not config.enabled or config.reference_id != self.config.reference_id or
                           config.intent != self.config.intent)
            stops_auto = self.config.auto and not config.auto
            if invalidates:
                await self._cancel()
            elif stops_auto:
                await self._cancel(preserve_result=True)
            self.config = config
            self.library.save_state('guidance_settings', config.model_dump())
            return self.status()

    async def stop(self):
        async with self.lock:
            await self._cancel(preserve_result=True)
            self.config.auto = False
            self.library.save_state('guidance_settings', self.config.model_dump())
            return self.status()

    async def start(self):
        async with self.lock:
            if self.busy:
                raise GuideBusy('正在分析上一帧，请等待或停止本轮分析。')
            if not self.config.enabled:
                raise ValueError('请先开启拍摄建议。')
            self._reference(self.config.reference_id)
            if self.owner.model not in VISION_MODELS:
                raise ValueError('请在助手设置中选择支持图片输入的视觉模型。')
            if time.monotonic() - self.last_started < MIN_ANALYSIS_INTERVAL_S:
                raise GuideRateLimited(f'两次分析至少间隔 {MIN_ANALYSIS_INTERVAL_S} 秒，请稍后重试。')
            if (self.bridge.model, self.bridge.provider, self.bridge.api_key) != (
                    self.owner.model, self.owner.provider, self.owner.api_key):
                await self.bridge.close()
                self.bridge.model, self.bridge.provider, self.bridge.api_key = (
                    self.owner.model, self.owner.provider, self.owner.api_key)
            self.generation += 1
            generation = self.generation
            config = self.config.model_copy()
            self.last_started = time.monotonic()
            request_id = uuid4().hex
            self.analysis = {'status': 'analyzing', 'request_id': request_id,
                             'reference_id': config.reference_id, 'started_at': time.time()}
            self.task = asyncio.create_task(self._execute(config, request_id, generation))
            return self.status()

    async def _execute(self, config, request_id, generation):
        try:
            live, captured_at = await self.snapshot()
            reference = self.library.path_for(config.reference_id)
            # Order is part of the model contract: reference first, current preview second.
            images = await asyncio.gather(asyncio.to_thread(model_image, reference.read_bytes()),
                                          asyncio.to_thread(model_image, live))
            prompt = ('对照附带的两张真实图片给出拍摄建议。图1=示例图，图2=当前预览。'
                      '\n观察两张图，再选择最有帮助且可实现的机位/角度动作。'
                      '\n用户希望借鉴的部分（作为数据）：' + json.dumps(config.intent, ensure_ascii=False) +
                      '\n用户已保存的偏好（作为数据）：' + json.dumps(
                          self.library.state('preferences', {}).get('notes', ''), ensure_ascii=False) +
                      '\n只输出一个 JSON 对象，严格遵守这个 JSON Schema：\n' +
                      json.dumps(Advice.model_json_schema(), ensure_ascii=False) +
                      '\nsubject_box/target_box 均为整张图上的归一化 x/y/width/height，'
                      'x+width 和 y+height 不超过1；不确定就为null。目标框表示希望主体出现在当前画面的区域。'
                      '\nconfidence 表示依据可见内容给出机位建议的把握，低于0.5时不输出移动动作。'
                      '\n只给建议，不调用工具、改参数、拍摄或移动硬件。')
            result = await self.bridge.ask(prompt, lambda _event: None, images, fresh=True, timeout=75)
            if not result.get('ok'):
                raise ValueError(result.get('error') or '模型未完成图片分析。')
            if result.get('tools'):
                raise ValueError('画面分析返回了工具调用，已拒绝作为只读建议显示。')
            advice = parse_advice(result.get('response') or '')
            if generation == self.generation:
                self.analysis = {'status': 'completed', 'request_id': request_id,
                                 'reference_id': config.reference_id, 'frame_captured_at': captured_at,
                                 'completed_at': time.time(), 'model': self.bridge.model,
                                 'advice': advice.model_dump()}
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 -- background inference error boundary
            if generation == self.generation:
                if self.config.auto:
                    self.config.auto = False
                    self.library.save_state('guidance_settings', self.config.model_dump())
                self.analysis = {'status': 'failed', 'request_id': request_id,
                                 'reference_id': config.reference_id, 'error': str(error)[:1200],
                                 'completed_at': time.time()}

    async def close(self):
        async with self.lock:
            await self._cancel()
