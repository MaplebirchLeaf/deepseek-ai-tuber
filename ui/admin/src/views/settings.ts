import {api} from '../api';
import type {Context} from '../context';
import {bound} from '../forms';
import {button, card, el, field, grid, note, output, row, showResult} from '../dom';
import {getPath, parseObject} from '../state';
import {array, object, string} from '../types';

export function brainPage(ctx: Context): HTMLElement {
  const root = el('div', 'page-stack');
  const provider = card('主模型接口', '两只鲸鱼继续使用各自人设与记忆，共用接口。查询模型列表不会生成回复。');
  const list = el('datalist'); list.id = 'model-options';
  const model = bound(ctx, '模型 ID', ['chatgpt', 'model']);
  model.querySelector('input')?.setAttribute('list', list.id);
  provider.append(grid(
    bound(ctx, '对话处理方式', ['chat_type'], {options: {chatgpt: '兼容 API 模型', reread: '离线复读', none: '不自动回复'}}),
    bound(ctx, 'API 地址', ['openai', 'api']),
    bound(ctx, 'API Key', ['openai', 'api_key'], {kind: 'secret-list'}), model,
    bound(ctx, '最大输出 token', ['chatgpt', 'max_tokens'], {kind: 'number', min: 1, max: 32768}),
    bound(ctx, '每次启动请求上限', ['chatgpt', 'request_limit'], {kind: 'number', min: 0, max: 1000,
      help: '0 不设次数上限；速率与急停仍生效。'})
  ), list, row(button('查询已保存接口的模型列表', async () => {
    if (ctx.dirty()) {ctx.notice('请先保存接口配置，再查询模型列表。', 'info'); return;}
    const result = await ctx.task(() => api('/api/providers/models', 'POST', {}));
    if (result === undefined) return;
    const payload = object(result), entries = array(payload.models || payload.data || result);
    list.replaceChildren();
    for (const item of entries) {const option = el('option'); option.value = typeof item === 'string' ? item : string(object(item).id); if (option.value) list.append(option);}
    ctx.notice(`找到 ${list.children.length} 个模型，输入框可直接选择或填写。`, 'success');
  })));
  root.append(provider);
  const backup = card('备用模型接口', '主接口故障时使用独立的备用地址、模型和 Key，不会把主 Key 发给备用服务。');
  backup.append(grid(
    bound(ctx, '接口切换方式', ['llm_failover', 'mode'], {fallback: 'off', options: {
      off: '仅使用主接口', auto: '主接口故障时自动备用', backup: '优先使用备用接口'},
      help: '先填写备用 Key 再启用。自动模式每轮最多切换一次；优先备用不会请求主接口。'}),
    bound(ctx, '备用 API 地址', ['llm_failover', 'api'], {fallback: 'https://api.deepseek.com'}),
    bound(ctx, '备用模型 ID', ['llm_failover', 'model'], {fallback: 'deepseek-flash'}),
    bound(ctx, '备用 API Key', ['llm_failover', 'api_key'], {kind: 'secret',
      help: '请在本机填写 DeepSeek 官方 Key；留空保留已保存的值。两套密钥独立保存。'})
  ), note('新版能力链载入后，接口地址、Key、模型与切换方式在下一次请求生效，正在进行的请求不被打断。声音、人设等其它设置仍按各自提示生效。'));
  root.append(backup);
  const actors = grid();
  for (const [section, label] of [['chatgpt', '大鲸鱼'], ['small_character', '小鲸鱼']]) {
    const actor = card(`${label} · 人设与记忆`, section === 'small_character' ? '独立模型会话、人设与记忆，复用上方接口；由原调度器协调发言。QQ尚未接入。' : '当前主讲与游戏操作角色；历史以角色、渠道和会话 ID 隔离。');
    if (section === 'small_character') actor.append(grid(
      bound(ctx, '启用小鲸鱼独立自主大脑', [section, 'autonomy', 'enabled'], {kind: 'checkbox'}),
      bound(ctx, '自主发言最短间隔（秒）', [section, 'autonomy', 'interval_seconds'], {kind: 'number', min: 1, max: 300, fallback: 45})));
    actor.append(grid(bound(ctx, '角色名称', [section, 'name'], {fallback: label}),
      bound(ctx, '角色 ID', [section, 'character_id'], {fallback: section === 'chatgpt' ? 'main' : 'pet', help: '改变 ID 会切换历史查询范围，请保留原值。'}),
      bound(ctx, '渠道 ID', [section, 'channel'], {fallback: 'live', help: '保留原渠道才能继续读取对应历史。'})),
      bound(ctx, `${label}人设`, [section, 'preset'], {kind: 'textarea', rows: 6}),
      grid(bound(ctx, '启用上下文记忆', [section, 'memory', 'enabled'], {kind: 'checkbox', fallback: true}),
        bound(ctx, '重启后恢复记忆', [section, 'memory', 'persist'], {kind: 'checkbox', fallback: false}),
        bound(ctx, '上下文轮数', [section, 'memory', 'max_turns'], {kind: 'number', fallback: 12, min: 1, max: 50})),
      bound(ctx, '长期记忆词库', [section, 'memory', 'facts'], {kind: 'textarea', rows: 5,
        help: '人工维护已确认的事实。窗口轮数不会删除已入库历史。'}));
    const replies = el('textarea'); replies.rows = 4;
    const bufferKey = `${section}.quick_replies`;
    replies.value = ctx.fieldBuffers.get(bufferKey) ?? JSON.stringify(object(getPath(ctx.draft.value, [section, 'memory', 'quick_replies'])), null, 2);
    const error = el('span', 'field-error');
    if (ctx.invalidFields.has(bufferKey)) error.textContent = '此处有尚未应用的无效 JSON，草稿已保留。';
    replies.addEventListener('input', () => {
      try {const parsed = parseObject(replies.value); ctx.draft.change([section, 'memory', 'quick_replies'], parsed); error.textContent = ''; ctx.invalidFields.delete(bufferKey); ctx.fieldBuffers.delete(bufferKey);}
      catch {ctx.fieldBuffers.set(bufferKey, replies.value); ctx.invalidFields.add(bufferKey); error.textContent = '请输入触发词与回答的 JSON 对象；当前无效内容未应用。';}
      ctx.changed();
    });
    actor.append(field('快捷回答 JSON', replies, '精确匹配整句；留空对象 {} 即不启用。'), error);
    actors.append(actor);
  }
  root.append(actors); return root;
}

export function advancedPage(ctx: Context): HTMLElement {
  const root = card('完整配置', '所有原平台、供应商和可选功能均保留。未知字段原样合并；接口凭据以占位符显示。');
  root.append(note('占位值 __DAFEIYU_KEEP_SECRET__ 表示保留已保存凭据。不要删掉它来“脱敏”；后台不会返回当前密钥。'));
  root.append(note('database.path 是当前受保护数据库的位置，不能在此切换。先将记忆包恢复到新目录，再用生成的 profile.json 明确启动；当前记忆库继续保留。'));
  const editor = el('textarea', 'json-editor'); editor.rows = 26; editor.spellcheck = false;
  editor.value = ctx.rawBuffer ?? JSON.stringify(ctx.draft.value, null, 2);
  const error = el('p', 'field-error');
  editor.addEventListener('input', () => {
    ctx.rawBuffer = editor.value;
    try {ctx.draft.replace(parseObject(editor.value)); ctx.rawInvalid = false; error.textContent = '';}
    catch (failure) {ctx.rawInvalid = true; error.textContent = failure instanceof Error ? failure.message : 'JSON 无效';}
    ctx.changed(true);
  });
  root.append(field('配置 JSON', editor), error);
  root.append(row(button('格式化 JSON', () => {
    try {const value = parseObject(editor.value); editor.value = JSON.stringify(value, null, 2); ctx.draft.replace(value); ctx.rawBuffer = editor.value; ctx.rawInvalid = false; error.textContent = ''; ctx.changed(true);}
    catch (failure) {ctx.notice(failure instanceof Error ? failure.message : 'JSON 无效', 'error');}
  })));
  return root;
}

export function speechSettings(ctx: Context): HTMLElement {
  const root = card('声音服务', '由原 Python TTS 和播放器处理，管理界面不创建另一套声音队列。');
  root.append(grid(bound(ctx, '主讲语音服务', ['audio_synthesis_type'], {options: {'edge-tts': 'Edge 免费语音', fish_audio: 'Fish Audio', test_tone: '本地测试音', none: '不合成'}}),
    bound(ctx, 'Edge 音色', ['edge-tts', 'voice']),
    bound(ctx, '语速', ['edge-tts', 'rate']), bound(ctx, '音量', ['edge-tts', 'volume']),
    bound(ctx, 'Edge 代理（可留空）', ['edge-tts', 'proxy']),
    bound(ctx, 'Edge 边收边播', ['edge-tts', 'streaming'], {kind: 'checkbox', fallback: false})));
  root.append(note('Edge 边收边播同时用于选择 Edge 的小鲸鱼，保留各自音色。需要当前锁定的 Edge 7.3.1 和 FFmpeg；保存后重新运行核心生效。'));
  const fish = el('details'); fish.append(el('summary', '', 'Fish Audio 设置'));
  fish.append(grid(bound(ctx, 'Fish Key', ['fish_audio', 'api_key'], {kind: 'secret'}),
    bound(ctx, '音色 reference_id', ['fish_audio', 'reference_id']),
    bound(ctx, 'Fish 模型', ['fish_audio', 'model'], {options: {'s2.1-pro-free': 's2.1-pro-free（免费开发型号）'}}),
    bound(ctx, 'Fish 语速', ['fish_audio', 'speed'], {kind: 'number', min: .5, max: 2, step: '.05'}),
    bound(ctx, 'Fish 边收边播', ['fish_audio', 'streaming'], {kind: 'checkbox', fallback: false}),
    bound(ctx, 'Fish 延迟模式', ['fish_audio', 'latency'], {options: {normal:'普通', balanced:'平衡', low:'低延迟'}, fallback:'normal'})));
  fish.append(note('边收边播复用原播放器，适合直播短回复；整段台词审核后才播放。保存后重启能力链生效，关闭即可恢复完整文件播放。'));
  root.append(fish);
  const pet = el('details'); pet.append(el('summary', '', '小鲸鱼声音资料'));
  pet.append(grid(bound(ctx, '小角色语音服务', ['small_character', 'speech', 'provider']),
    bound(ctx, '小角色音色', ['small_character', 'speech', 'voice'])));
  root.append(pet, note('试听会使用已保存的主讲语音服务；测试音不联网，在线 TTS 会向当前服务发送试听文本。'));
  const speech = el('textarea'); speech.rows = 2; speech.value = '大家好，我是大鲸鱼。这是一段本地语音测试。';
  const result = output('试听结果');
  root.append(field('试听文本', speech), row(button('试听当前已保存音色', async () => {
    if (ctx.dirty()) {ctx.notice('请先保存声音配置，并重新运行核心。', 'info'); return;}
    const value = await ctx.task(() => api('/api/speech', 'POST', {content: speech.value, username: '本地试听'}));
    if (value !== undefined) showResult(result, value);
  })), result);
  return root;
}
