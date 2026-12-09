from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from uuid import uuid4


class AgentBridge:
    """Owns the official DSH worker; no alternate LLM loop or simulated success."""

    def __init__(self, root: Path, endpoint: str, token: str, role: str = 'photographer'):
        self.root, self.endpoint, self.token = root, endpoint, token
        self.role = role
        self.process = None
        self.reader = None
        self.stderr_task = None
        self.pending = {}
        self.lock = asyncio.Lock()
        self.active = False
        self.remaining = 3
        self.capture_uncertain = False
        self.stop_capture = threading.Event()
        self.last_error = None
        self.model = os.environ.get('SONY_AGENT_MODEL', 'deepseek-flash')
        self.provider = os.environ.get('SONY_AGENT_PROVIDER') or (
            'deepseek-official' if os.environ.get('DEEPSEEK_API_KEY') else 'deepseek-account')
        self.stderr_tail = ''
        self.config_path = Path(os.environ.get('SONY_AGENT_DATA', str(root / 'data'))) / 'model-config.json'
        if self.config_path.exists():
            config = json.loads(self.config_path.read_text())
            self.model = config.get('model', self.model)
            self.provider = config.get('provider', self.provider)
            self.api_key = config.get('api_key')
        else:
            self.api_key = None

    def status(self):
        return {'runtime': 'DeepSeek Harness', 'model': self.model, 'provider': self.provider,
                'installed': (self.root / 'node_modules/@deepseek-ai/dsh-sdk-client').is_dir(),
                'running': self.process is not None and self.process.returncode is None,
                'busy': self.active, 'remaining_shots': self.remaining, 'error': self.last_error}

    async def start(self):
        if self.process and self.process.returncode is None:
            return
        self.process = await asyncio.create_subprocess_exec(
            'node', str(self.root / 'dsh/worker.mjs'), cwd=self.root,
            env={**os.environ, 'SONY_AGENT_ENDPOINT': self.endpoint, 'SONY_AGENT_TOKEN': self.token,
                 'SONY_AGENT_MODEL': self.model, 'SONY_AGENT_DATA': str(self.config_path.parent),
                 'SONY_AGENT_PROVIDER': self.provider,
                 'SONY_AGENT_ROLE': self.role,
                 **({'DEEPSEEK_API_KEY': self.api_key} if self.api_key else {})},
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        self.reader = asyncio.create_task(self._read())
        self.stderr_task = asyncio.create_task(self._stderr(self.process))

    async def _stderr(self, process):
        while True:
            line = await process.stderr.readline()
            if not line:
                break
            # Retained locally for diagnostics. Never send raw runtime logs/credentials to the browser.
            self.stderr_tail = (self.stderr_tail + line.decode(errors='replace'))[-4000:]

    async def _read(self):
        process = self.process
        try:
            while line := await process.stdout.readline():
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                pending = self.pending.get(message.get('id'))
                if not pending:
                    continue
                future, callback = pending
                if message.get('type') == 'event':
                    callback(message)
                elif not future.done():
                    future.set_result(message)
        finally:
            for future, _ in self.pending.values():
                if not future.done():
                    future.set_exception(RuntimeError('DSH 进程已结束，请检查模型配置后重试。'))

    async def ask(self, prompt: str, callback, images: list[str] | None = None,
                  fresh: bool = False, timeout: float = 180):
        if self.lock.locked():
            raise RuntimeError('助手正在处理上一条消息。可等待或点击停止。')
        async with self.lock:
            self.active, self.remaining, self.last_error = True, 3, None
            self.capture_uncertain = False
            self.stop_capture = threading.Event()
            try:
                await self.start()
                request_id = uuid4().hex
                future = asyncio.get_running_loop().create_future()
                self.pending[request_id] = (future, callback)
                payload = {'id': request_id, 'prompt': prompt, 'images': images or [], 'fresh': fresh}
                self.process.stdin.write((json.dumps(payload) + '\n').encode())
                await self.process.stdin.drain()
                try:
                    result = await asyncio.wait_for(asyncio.shield(future), timeout=timeout)
                except TimeoutError:
                    await self.close()
                    if self.role == 'guide':
                        raise RuntimeError('画面分析超时，已停止本轮分析；实时预览不受影响。') from None
                    raise RuntimeError('助手超过 180 秒未结束，已关闭 DSH；进行中的曝光仍会收尾，不会自动重拍。') from None
                finally:
                    self.pending.pop(request_id, None)
                if not result.get('ok'):
                    self.last_error = result.get('error', 'DSH 未完成本轮推理。')
                return result
            except Exception as error:
                self.last_error = str(error)
                raise
            finally:
                self.stop_capture.set()
                self.active = False

    async def close(self):
        self.stop_capture.set()
        process = self.process
        if process and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 2 if self.role == 'guide' else 14)
            except TimeoutError:
                process.kill()
                await process.wait()
        if self.reader:
            await asyncio.gather(self.reader, return_exceptions=True)
        if self.stderr_task:
            await asyncio.gather(self.stderr_task, return_exceptions=True)
        self.process = None

    async def configure(self, model: str, api_key: str | None = None, provider: str | None = None):
        if self.active:
            raise ValueError('请先等待助手完成或停止本轮对话，再修改模型。')
        if model not in ('deepseek-flash', 'deepseek-v4-flash-vision-exp', 'deepseek-v4-flash', 'deepseek-v4-pro'):
            raise ValueError('不支持的模型名称。')
        if provider not in (None, 'deepseek-account', 'deepseek-official'):
            raise ValueError('不支持的模型连接方式。')
        await self.close()
        self.model = model
        self.provider = provider or ('deepseek-official' if api_key else self.provider)
        if api_key is not None:
            self.api_key = api_key.strip() or None
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.config_path.with_suffix('.tmp')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as file:
            json.dump({'model': self.model, 'provider': self.provider, 'api_key': self.api_key}, file)
        temporary.replace(self.config_path)
        return {'ok': True, 'model': self.model, 'note': '设置已保存在本机，下一轮对话生效。'}


class CaptureBudget:
    def __init__(self):
        self.times = []

    def consume(self, agent: AgentBridge, count: int, from_agent: bool):
        now = time.monotonic()
        self.times = [t for t in self.times if now - t < 60]
        if len(self.times) + count > 12:
            raise ValueError('已达到每分钟 12 次拍摄上限，请稍后继续。')
        if from_agent:
            if not agent.active or agent.stop_capture.is_set():
                raise ValueError('此轮助手已结束或已停止，不再执行排队的拍摄请求。')
            if agent.capture_uncertain:
                raise ValueError('本轮已有结果未知的曝光，禁止自动补拍。请先检查照片库和存储卡。')
            if count > agent.remaining:
                raise ValueError('本轮助手的 3 次曝光预算已用完。请先回看结果，再由用户发起下一轮。')
            agent.remaining -= count
        self.times.extend([now] * count)
