import {api} from '../api';
import type {Context} from '../context';
import {bound} from '../forms';
import {button, card, el, grid, input, note, output, row, showResult} from '../dom';
import {array, object, string} from '../types';

const GAME_FAILURES: Record<string, string> = {
  rpc_provider_failed: '游戏模型请求未完成',
  game_frame_rejected: '游戏画面未通过校验',
  game_session_unavailable: '游戏会话暂不可用',
  thinking_invalid_completion_message: '游戏模型未给出可执行操作',
};

export function toolsPage(ctx: Context): HTMLElement {
  const root = el('div', 'page-stack');
  const music = card('网易云歌曲小站', '直播间发送「点歌 歌名 歌手」，也支持「点歌 网易云链接」或「点歌 歌曲编号」。切歌不打断聊天。');
  const current = el('p', 'large-status', '正在连接歌曲状态…');
  const queue = el('p', 'preline muted');
  const musicError = el('p', 'field-error');
  const recommendationStatus = el('p', 'muted');
  const keyword = input('歌曲链接 / 编号 / 歌名', '', 'text', '建议优先使用网易云歌曲链接或编号。'); keyword.input.maxLength = 120;
  async function refreshMusic(): Promise<void> {
    try {
      const value = object(await api('/api/music/status'));
      if (!current.isConnected) return;
      const title = string(value.current_title);
      current.textContent = value.stopping || value.cancelling ? '正在切换歌曲…'
        : value.playing === true && title ? `正在播放：${title}`
        : value.preparing === true && title ? `正在准备：${title}`
        : value.resolving ? `正在获取：${string(value.resolving)}` : '当前没有播放歌曲';
      const waiting = [...array(value.queued_titles), ...array(value.pending_requests)].map(value => string(value));
      queue.textContent = waiting.length ? `歌曲队列\n${waiting.map((title, index) => `${index + 1}. ${title}`).join('\n')}` : '歌曲队列：空';
      const daily = object(value.recommendations);
      const source = value.recommendations_source === 'popular' ? '大众流行热歌' : '每日推荐';
      recommendationStatus.textContent = value.recommendations_paused ? `${source}已暂停；再次点歌后会接着播放。`
        : !value.recommendations_enabled ? '自动音乐未开启'
        : daily.blocked_today ? '今日推荐暂没有可播放曲目，观众点歌仍可使用。'
        : Number(daily.retry_seconds)>0 ? `${source}稍候 ${Number(daily.retry_seconds)} 秒再试，观众点歌优先。`
        : `${source}：${Number(daily.cached_songs)||0} 首已就绪 · 有点歌先播点歌，无人点歌再回推荐`;
      musicError.textContent = string(value.last_error);
    } catch (error) {current.textContent = '歌曲核心未连接'; musicError.textContent = error instanceof Error ? error.message : '状态读取失败';}
  }
  async function control(action: string): Promise<void> {
    const result = await ctx.task(() => api('/api/music/control', 'POST', {action, keyword: action === 'request' ? keyword.input.value : ''}));
    if (result !== undefined) {if (action === 'request') keyword.input.value = ''; await refreshMusic();}
  }
  music.append(current, queue, recommendationStatus, musicError, keyword.wrapper,
    row(button('点播这首', () => control('request'), 'primary'), button('下一首', () => control('skip')), button('停止歌曲并清空队列', () => control('stop')), button('刷新歌曲状态', refreshMusic)));
  const settings = el('details'); settings.append(el('summary', '', '点歌与音乐工具设置'));
  settings.append(grid(bound(ctx, '启用点歌', ['choose_song', 'enable'], {kind: 'checkbox'}),
    bound(ctx, '无人点歌时自动播放', ['choose_song', 'daily_recommendations', 'enabled'], {kind: 'checkbox', fallback: false,
      help: '播放选定曲单，观众点歌优先插播。保存后重新运行核心生效。'}),
    bound(ctx, '自动音乐曲单', ['choose_song', 'daily_recommendations', 'source'], {fallback: 'daily',
      options: {popular: '大众流行 · 网易云热歌榜', daily: '会员每日推荐'},
      help: '热歌榜使用网易云官方榜单；每日推荐按你的账号喜好。沿用账号实际播放权限。'}),
    bound(ctx, '允许主播调用音乐工具', ['game_agent', 'broadcast_tools', 'enable'], {kind: 'checkbox'}),
    bound(ctx, '队列上限', ['choose_song', 'queue_limit'], {kind: 'number', min: 1, max: 20}),
    bound(ctx, '点歌间隔（秒）', ['choose_song', 'request_cooldown'], {kind: 'number', min: 0, max: 60}),
    bound(ctx, '音乐基础音量（保存后重启）', ['choose_song', 'volume'], {kind: 'number', min: 0, max: 1, step: '.05',
      help: '0.10 表示10%。它只控制歌曲，不改变人声、游戏或电脑扬声器；主播的临时音乐微调在此基础上相乘。'}),
    bound(ctx, '说话时保留的音乐比例', ['choose_song', 'duck_ratio'], {kind: 'number', min: 0, max: 1, step: '.05',
      help: '1 表示音乐保持恒定，不随说话自动升降；小于1才启用自动压低。保存后重新运行核心生效。'})));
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
  const gameFailure = el('p', 'badge warning'); gameFailure.hidden = true;
  gameFailure.setAttribute('role', 'status'); gameFailure.setAttribute('aria-label', '自主游玩暂停原因');
  const refreshGame = async () => {
    try {
      const value = object(await api('/api/game/status'));
      if (!gameStatus.isConnected) return;
      const error = value.autonomy_last_error;
      const failed = error !== undefined && error !== null && error !== '';
      const code = typeof error === 'string' ? error : '';
      const known = Object.prototype.hasOwnProperty.call(GAME_FAILURES, code);
      gameFailure.hidden = !failed;
      gameFailure.textContent = !failed ? '' : `${value.mode === 'manual' ? '自主游玩已暂停' : '游戏运行提醒'}：${known ? GAME_FAILURES[code] : '遇到异常，请查看运行记录'}。排查后点「恢复游戏工具」手动继续，不会自动恢复。`;
      // Older cores may omit this field. Unknown values must never echo provider details.
      showResult(gameStatus, failed && !known ? {...value, autonomy_last_error: 'unclassified_game_error'} : value);
    }
    catch (error) {gameStatus.textContent = error instanceof Error ? error.message : '游戏状态读取失败';}
  };
  game.append(grid(bound(ctx, '启用游戏工具', ['game_agent', 'enable'], {kind: 'checkbox'}), bound(ctx, '允许工具使用在线模型', ['game_agent', 'allow_network_llm'], {kind: 'checkbox'})),
    grid(bound(ctx, '启用自主游玩', ['game_agent', 'autonomy', 'enabled'], {kind: 'checkbox'}),
      bound(ctx, '安静多久后自主决策（秒）', ['game_agent', 'autonomy', 'interval_seconds'], {kind: 'number', min: 1, max: 300, fallback: 10}),
      bound(ctx, '启动人声增益（%）', ['game_agent', 'broadcast_tools', 'initial_mix', 'speech'], {kind: 'number', min: 0, max: 100, fallback: 100,
        help: '保存后重新运行核心生效，只控制回复人声，不改变角色音色。'}),
      bound(ctx, '启动音乐微调（%）', ['game_agent', 'broadcast_tools', 'initial_mix', 'music'], {kind: 'number', min: 0, max: 100, fallback: 100,
      help: '音乐基础音量×此比例。例如基础10%、微调100%时仍为10%。保存后重启生效；运行中的工具调整仅对本次有效。'}),
      bound(ctx, '每次启动游戏操作上限', ['game_agent', 'session_action_limit'], {kind: 'number', min: 1, max: 200})),
    bound(ctx, '当前游戏目标', ['game_agent', 'autonomy', 'goal'], {kind: 'textarea', rows: 4,
      help: '描述目标，由角色自己观察和规划。不要填后台资料、逐点脚本或账户信息。'}),
    note('直播音量仅调节原播放器的虚拟通道，不改变电脑实体扬声器。保存后重新运行核心生效。'), gameFailure, gameStatus,
    row(...([['resume', '恢复游戏工具'], ['pause', '暂停游戏工具'], ['takeover', '人工接管'], ['estop', '游戏急停']] as const).map(([action, title]) => button(title, async () => {
      await ctx.task(() => api('/api/game/control', 'POST', {action})); await refreshGame();
    }, action === 'estop' ? 'danger' : 'secondary'))));
  root.append(music, grid(account, game));
  ctx.refreshers.push(refreshMusic, refreshGame); void refreshCredential(); return root;
}
