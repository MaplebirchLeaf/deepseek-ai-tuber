import {api} from '../api';
import type {Context} from '../context';
import {bound} from '../forms';
import {button, card, el, grid, input, note, output, row, showResult} from '../dom';
import {array, object, string} from '../types';

export function toolsPage(ctx: Context): HTMLElement {
  const root = el('div', 'page-stack');
  const music = card('网易云点歌', '歌曲使用独立播放通道；切歌和停止歌曲不清除聊天语音。');
  const current = el('p', 'large-status', '正在连接歌曲状态…');
  const queue = el('p', 'preline muted');
  const musicError = el('p', 'field-error');
  const keyword = input('歌曲链接 / 编号 / 歌名', '', 'text', '建议优先使用网易云歌曲链接或编号。'); keyword.input.maxLength = 120;
  async function refreshMusic(): Promise<void> {
    try {
      const value = object(await api('/api/music/status'));
      if (!current.isConnected) return;
      current.textContent = value.current_title ? `正在播放：${string(value.current_title)}` : value.resolving ? `正在获取：${string(value.resolving)}` : value.cancelling ? '正在等待取消请求结束' : '当前没有播放歌曲';
      const waiting = [...array(value.queued_titles), ...array(value.pending_requests)].map(value => string(value));
      queue.textContent = waiting.length ? `歌曲队列\n${waiting.map((title, index) => `${index + 1}. ${title}`).join('\n')}` : '歌曲队列：空';
      musicError.textContent = string(value.last_error);
    } catch (error) {current.textContent = '歌曲核心未连接'; musicError.textContent = error instanceof Error ? error.message : '状态读取失败';}
  }
  async function control(action: string): Promise<void> {
    const result = await ctx.task(() => api('/api/music/control', 'POST', {action, keyword: action === 'request' ? keyword.input.value : ''}));
    if (result !== undefined) {if (action === 'request') keyword.input.value = ''; await refreshMusic();}
  }
  music.append(current, queue, musicError, keyword.wrapper,
    row(button('加入歌曲队列', () => control('request'), 'primary'), button('下一首', () => control('skip')), button('停止歌曲并清空队列', () => control('stop')), button('刷新歌曲状态', refreshMusic)));
  const settings = el('details'); settings.append(el('summary', '', '点歌与音乐工具设置'));
  settings.append(grid(bound(ctx, '启用点歌', ['choose_song', 'enable'], {kind: 'checkbox'}),
    bound(ctx, '允许主播调用音乐工具', ['music_agent', 'enable'], {kind: 'checkbox'}),
    bound(ctx, '队列上限', ['choose_song', 'queue_limit'], {kind: 'number', min: 1, max: 20}),
    bound(ctx, '点歌间隔（秒）', ['choose_song', 'request_cooldown'], {kind: 'number', min: 0, max: 60}),
    bound(ctx, '音乐音量', ['choose_song', 'volume'], {kind: 'number', min: 0, max: 1, step: '.05'}),
    bound(ctx, '说话时音乐音量比例', ['choose_song', 'duck_ratio'], {kind: 'number', min: 0, max: 1, step: '.05'})));
  music.append(settings);
  const account = card('网易云登录态', '读取只显示配置状态，现有 MUSIC_U 不会回传浏览器。');
  const accountState = el('p', 'muted', '正在检查登录态…');
  const credential = input('新的 MUSIC_U 登录凭据', '', 'password', '留空不修改。它相当于登录钥匙，请不要发到聊天。');
  async function refreshCredential(): Promise<void> {
    const value = await ctx.task(() => api('/api/music/credential'));
    if (value !== undefined) accountState.textContent = object(value).configured ? '已保存登录态；实际会员播放权限需点歌验证。' : '尚未保存登录态。';
  }
  account.append(accountState, credential.wrapper, row(button('保存登录态', async () => {
    if (!credential.input.value.trim()) {ctx.notice('请输入新的 MUSIC_U。', 'info'); return;}
    const value = await ctx.task(() => api('/api/music/credential', 'PUT', {value: credential.input.value}), '登录态已保存在本机');
    if (value !== undefined) {credential.input.value = ''; await refreshCredential();}
  })));
  const game = card('自主游戏与直播工具', '由当前角色依据游戏画面、目标和记忆选择操作；新弹幕优先，人工接管和急停随时有效。');
  const gameStatus = output('游戏工具状态');
  const refreshGame = async () => {
    try {const value = await api('/api/game/status'); if (gameStatus.isConnected) showResult(gameStatus, value);}
    catch (error) {gameStatus.textContent = error instanceof Error ? error.message : '游戏状态读取失败';}
  };
  game.append(grid(bound(ctx, '启用游戏工具', ['game_agent', 'enable'], {kind: 'checkbox'}), bound(ctx, '允许工具使用在线模型', ['game_agent', 'allow_network_llm'], {kind: 'checkbox'})),
    grid(bound(ctx, '启用自主游玩', ['game_agent', 'autonomy', 'enabled'], {kind: 'checkbox'}),
      bound(ctx, '安静多久后自主决策（秒）', ['game_agent', 'autonomy', 'interval_seconds'], {kind: 'number', min: 1, max: 300, fallback: 10}),
      bound(ctx, '允许自主点歌、混音和角色反馈', ['game_agent', 'broadcast_tools', 'enable'], {kind: 'checkbox'}),
      bound(ctx, '初始人声音量（%）', ['game_agent', 'broadcast_tools', 'initial_mix', 'speech'], {kind: 'number', min: 0, max: 100, fallback: 85}),
      bound(ctx, '初始音乐音量（%）', ['game_agent', 'broadcast_tools', 'initial_mix', 'music'], {kind: 'number', min: 0, max: 100, fallback: 75}),
      bound(ctx, '每次启动游戏操作上限', ['game_agent', 'session_action_limit'], {kind: 'number', min: 1, max: 200})),
    bound(ctx, '当前游戏目标', ['game_agent', 'autonomy', 'goal'], {kind: 'textarea', rows: 4,
      help: '描述目标，由角色自己观察和规划。不要填后台资料、逐点脚本或账户信息。'}),
    note('直播音量仅调节原播放器的虚拟通道，不改变电脑实体扬声器。保存后重新运行核心生效。'), gameStatus,
    row(...([['resume', '恢复游戏工具'], ['pause', '暂停游戏工具'], ['takeover', '人工接管'], ['estop', '游戏急停'], ['reset', '复位']] as const).map(([action, title]) => button(title, async () => {
      await ctx.task(() => api('/api/game/control', 'POST', {action})); await refreshGame();
    }, action === 'estop' ? 'danger' : 'secondary'))));
  root.append(music, grid(account, game));
  ctx.refreshers.push(refreshMusic, refreshGame); void refreshCredential(); return root;
}
