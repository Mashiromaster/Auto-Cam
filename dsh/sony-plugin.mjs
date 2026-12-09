/** Native Cordis plugin for the official DeepSeek Harness. */
export const name = 'sony-cam-agent'
export const inject = ['tools', 'systemPrompt', 'attachments']

export async function apply(ctx) {
  const endpoint = process.env.SONY_AGENT_ENDPOINT || 'http://127.0.0.1:8765'
  const token = process.env.SONY_AGENT_TOKEN
  if (!token) throw new Error('SONY_AGENT_TOKEN is required; launch through the Sony Cam Agent scripts.')

  async function request(path, method = 'GET', body, signal) {
    const response = await fetch(`${endpoint}${path}`, {
      method, headers: { 'content-type': 'application/json', 'x-sony-token': token, 'x-sony-agent': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(150_000)]) : AbortSignal.timeout(150_000),
    })
    const data = await response.json()
    if (!response.ok || data.ok === false) {
      const error = new Error(data.error || data.detail || `HTTP ${response.status}`)
      error.details = data
      throw error
    }
    let attachment
    if (data.image?.data) {
      attachment = await ctx.attachments.saveImage({
        data: Buffer.from(data.image.data, 'base64'), mediaType: data.image.mimeType || 'image/jpeg',
        name: 'sony-preview.jpg',
      })
      delete data.image
    }
    return { status: 'success', summary: '已获得实际执行结果', data, ...(attachment ? { attachment } : {}) }
  }

  function register(name, description, properties, required, run) {
    ctx.tools.register({
      name, description,
      parameters: { type: 'object', properties, required, additionalProperties: false },
      output: {
        schema: { type: 'object', properties: {
          status: { type: 'string' }, summary: { type: 'string' },
          data: { type: 'object', additionalProperties: true },
          attachment: { type: 'object', additionalProperties: true },
        }, required: ['status', 'summary', 'data'], additionalProperties: false },
        render(_args, value) {
          const { attachment, ...text } = value
          return [{ type: 'text', text: JSON.stringify(text) },
            ...(attachment ? [{ type: 'image', attachment }] : [])]
        },
      },
      async execute(args, exec) {
        try { return await run(args, exec.signal) }
        catch (error) {
          if (exec.signal?.aborted) throw error
          throw new Error(JSON.stringify({ status: 'error', summary: String(error.message || error),
            data: { ...error.details, uncertain: error.details?.uncertain ?? (!error.details && name === 'sony_capture'),
              retry_capture: false } }), { cause: error })
        }
      },
    })
  }
  const str = (description) => ({ type: 'string', description })
  const id = str('照片 id，从照片列表或拍摄返回值取得')

  register('sony_status', '查询真实相机、当前画面输入、驱动、运动硬件、DSH 与拍摄任务状态；涉及当前状态时先调用。', {}, [],
    (_a, s) => request('/api/status', 'GET', undefined, s))
  register('sony_connect', '发现并连接电脑上的 Sony 相机；USB 标签可能错误，以 PTP 机身身份为准。',
    { port: str('多台设备时使用发现到的 USB 端口；单台可省略') }, [],
    (a, s) => request('/api/connect', 'POST', a, s))
  register('sony_settings', '读取当前曝光等参数、实际可选值和只读状态。更改前必须调用，不猜测值。', {}, [],
    (_a, s) => request('/api/settings?refresh=true', 'GET', undefined, s))
  register('sony_preview', '获取实际预览图和曝光统计；不会触发快门。纯文本模型无法查看图片时应说明。', {}, [],
    (_a, s) => request('/api/preview/data', 'GET', undefined, s))
  register('sony_apply_settings', '修改实际支持的拍摄参数并读回验证。changes 的值必须来自 sony_settings 的 choices。',
    { changes: { type: 'object', additionalProperties: { type: 'string' },
      description: '允许 iso/aperture/shutter/white_balance/exposure_comp/focus_mode/focus_area/exposure_mode/image_quality/image_size/jpeg_quality/transfer_size/transfer_format/drive_mode/creative_style/color_temp' } }, ['changes'],
    (a, s) => request('/api/settings', 'POST', a, s))
  register('sony_autofocus', '请求自动对焦。区分命令已提交和机身确认锁定；不支持时不可声称成功。', {}, [],
    (_a, s) => request('/api/focus', 'POST', {}, s))
  register('sony_capture', '用户要求拍摄时：Sony 输入释放实体快门并下载；电脑/手机输入保存当前画面快照，不触发快门。本轮最多 3 张；结果未知时禁止自动重试。',
    { count: { type: 'integer', minimum: 1, maximum: 3, default: 1 },
      interval_s: { type: 'number', minimum: 0, maximum: 30, default: 0 },
      intent: str('这次拍摄的意图，记录在照片元数据中') }, [],
    (a, s) => request('/api/capture', 'POST', a, s))
  register('sony_photos', '列出最近已归档的真实拍摄结果和照片 id，包含评分及风格版本。', {}, [],
    (_a, s) => request('/api/photos', 'GET', undefined, s))
  register('sony_review', '回看指定照片：返回实际图片和统计。技术分仅参考曝光，不等于审美评分或对焦证明。',
    { photo_id: id }, ['photo_id'],
    (a, s) => request(`/api/photos/${encodeURIComponent(a.photo_id)}/review`, 'GET', undefined, s))
  register('sony_style_context', '读取参考图库、照片统计、用户偏好和高评分照片；风格决策前调用。', {}, [],
    (_a, s) => request('/api/styles', 'GET', undefined, s))
  register('sony_grade', '创建独立调色版本，保留原片。支持预设和参考图色彩统计匹配；无法复制参考图内容、透视或光线。',
    { photo_id: id, preset: { type: 'string', enum: ['natural', 'soft_daylight', 'warm_film', 'cinema', 'monochrome'] },
      strength: { type: 'number', minimum: 0, maximum: 1 }, reference_id: str('可选：参考图 id') }, ['photo_id'],
    (a, s) => { const { photo_id, ...body } = a; return request(`/api/photos/${encodeURIComponent(photo_id)}/grade`, 'POST', body, s) })
  register('sony_rate', '根据用户反馈为照片评分或选中。不要把模型偏好冒充用户喜好。',
    { photo_id: id, rating: { type: 'integer', minimum: 0, maximum: 5 }, selected: { type: 'boolean' } }, ['photo_id'],
    (a, s) => { const { photo_id, ...body } = a; return request(`/api/photos/${encodeURIComponent(photo_id)}`, 'PATCH', body, s) })
  register('sony_save_preferences', '用户表达稳定偏好时保存；先读取现有偏好以保留用户已保存的选择。',
    { notes: str('用户喜欢/不喜欢的构图、光线和颜色'), reference_ids: { type: 'array', items: { type: 'string' }, maxItems: 12 },
      default_preset: { type: 'string', enum: ['natural', 'soft_daylight', 'warm_film', 'cinema', 'monochrome'] } }, ['notes'],
    (a, s) => request('/api/preferences', 'PATCH', a, s))

  ctx.systemPrompt.section({
    name: 'sony-cam-agent:photographer', order: 120, interpolate: false,
    text: `你是 Sony Cam Agent，专业、简洁地用中文帮助用户拍摄。所有相机操作使用 sony_* 原生工具。
工作台位于 ${endpoint}。先核实当前输入和相机状态，必要时 sony_connect。更改参数前读实际 choices 与 readonly；电脑/手机输入不支持 Sony 参数控制、独立自动对焦或实体快门，其拍摄只保存实时画面快照。用户请求拍摄时可执行完整的预览、调参、拍摄、回看、调色流程；普通咨询不触发快门。
先读用户风格与参考图，再结合现场制定可执行方案。每轮最多三次曝光；结果未知、预览失败或模型看不到图时禁止为修复显示而重拍。照片文件到达才可称拍照回传成功。AF 请求受理不是对焦确认。
区分拍摄前曝光/景深、实体机位、后期色彩。缺少云台或滑轨时只提供运镜与构图建议，不声称相机移动。参考图颜色匹配不等于复制光线或构图。统计技术分不等于个人审美。
sony_preview/sony_review 返回图片附件。只有模型实际可查看图片时才能描述图中内容；否则明确只能读取统计。上传参考图、预览与回看图片会交给当前模型处理。执行错误应报告真实原因，不能用 demo 或猜测填补。保存用户反馈用于后续偏好，保留原片。`,
  })
}
