// SPDX-License-Identifier: GPL-3.0-only
// Copyright (C) 2026 maplebirchleaf
/** Narrow JSONL adapter for Cua Driver 0.28; every native call stays in an authenticated child X11 display. */
import fs from 'node:fs';
import {execFile, spawn} from 'node:child_process';
import {promisify} from 'node:util';
import path from 'node:path';
import readline from 'node:readline';
import {setTimeout as delay} from 'node:timers/promises';
import {pathToFileURL, fileURLToPath} from 'node:url';

export function validateAction(value, width, height) {
  if (!value || typeof value !== 'object' || Array.isArray(value) || !Number.isSafeInteger(value.id) || value.id < 1) throw Error('无效动作编号。');
  const fields = {observe: [], move: ['x', 'y'], click: ['x', 'y'], right_click: ['x', 'y'], drag: ['fromX', 'fromY', 'toX', 'toY', 'duration_ms']}[value.op];
  if (!fields || Object.keys(value).some(key => !['id', 'op', ...fields].includes(key))) throw Error('隔离动作或字段无效。');
  const point = (x, y) => {
    if (!Number.isSafeInteger(x) || !Number.isSafeInteger(y) || x < 0 || y < 0 || x >= width || y >= height) throw Error('坐标超出隔离显示。');
  };
  if (['move', 'click', 'right_click'].includes(value.op)) point(value.x, value.y);
  if (value.op === 'drag') {
    point(value.fromX, value.fromY); point(value.toX, value.toY);
    if (value.duration_ms !== undefined && (!Number.isInteger(value.duration_ms) || value.duration_ms < 100 || value.duration_ms > 1200)) throw Error('拖拽时长须为100至1200毫秒。');
  }
  return value;
}

function privatePath(file, directory = false) {
  const info = fs.lstatSync(file);
  if ((directory ? !info.isDirectory() : !info.isFile()) || info.uid !== process.getuid() || (info.mode & 0o077)) throw Error('隔离状态权限无效。');
}

export function assertEnvironment(config, env = process.env) {
  if (config.app_id !== 4348910 || !/^:\d+$/.test(config.display) || !path.isAbsolute(config.state_dir) || !path.isAbsolute(config.authority)) throw Error('隔离配置无效。');
  if (env.DISPLAY !== config.display || env.XAUTHORITY !== config.authority || env.CUA_DRIVER_RS_ENABLE_WAYLAND !== '0' || env.XDG_SESSION_TYPE !== 'x11' || env.WAYLAND_DISPLAY || env.WAYLAND_SOCKET || env.AT_SPI_BUS_ADDRESS || env.NO_AT_BRIDGE !== '1' || env.DBUS_SESSION_BUS_ADDRESS !== `unix:path=${config.state_dir}/no-bus` || env.XDG_RUNTIME_DIR !== path.join(config.state_dir, 'runtime')) throw Error('未处于指定隔离显示，拒绝回退主桌面。');
}

function processStart(pid) {
  if (!Number.isSafeInteger(pid) || pid <= 1) return null;
  try {
    if (fs.statSync(`/proc/${pid}`).uid !== process.getuid()) return null;
    const fields = fs.readFileSync(`/proc/${pid}/stat`, 'utf8').split(')').at(-1).trim().split(/\s+/);
    return ['Z', 'X'].includes(fields[0]) ? null : fields[19];
  } catch {return null;}
}

const viewport = (bounds, width, height) => bounds && bounds.x === 0 && bounds.y === 0 && bounds.width === width && bounds.height === height;
export function selectGameWindow(windows, width, height, inspect = processStart) {
  const waiting = reason => ({ready: false, reason});
  const visible = windows.filter(window => window.isOnScreen && !window.minimized && window.onCurrentSpace !== false);
  const games = visible.filter(window => window.title === 'Probably Stolen' && window.appName === 'steam_app_4348910');
  if (games.length !== 1) return waiting(games.length ? 'ambiguous_game_window' : 'game_window_missing');
  const window = games[0], identity = inspect(window.pid);
  if (!identity || typeof window.windowId !== 'bigint' || window.windowId <= 0n) return waiting('game_window_identity_unavailable');
  if (!viewport(window.bounds, width, height)) return waiting('game_viewport_mismatch');
  if (typeof window.zIndex !== 'bigint') return waiting('window_order_unavailable');
  for (const other of visible) {
    if (other === window) continue;
    const b = other.bounds;
    if (b && [b.x, b.y, b.width, b.height].every(Number.isFinite) && (b.x >= width || b.y >= height || b.x + b.width <= 0 || b.y + b.height <= 0)) continue;
    if (typeof other.zIndex !== 'bigint' || other.zIndex >= window.zIndex) return waiting('window_occluded');
  }
  return {ready: true, window: {...window, processStart: identity}};
}

export async function windowBeforeInput(readWindows, expected, width, height, inspect = processStart) {
  const current = selectGameWindow(await readWindows(), width, height, inspect);
  if (!current.ready) return current;
  const window = current.window;
  return window.pid === expected.pid && window.windowId === expected.windowId && window.processStart === expected.processStart
    ? current : {ready: false, reason: 'game_window_identity_changed'};
}

export function validateWindowSnapshot(frame, window, width, height) {
  if (frame.pid !== window.pid || frame.windowId !== window.windowId || !viewport(frame.windowBounds, width, height) || frame.screenshotFrameValid === false || frame.degraded || frame.screenshotWidth !== width || frame.screenshotHeight !== height || (frame.screenshotScale !== undefined && frame.screenshotScale !== 1)) throw Error('游戏窗口截图身份或视口不匹配。');
}

async function focused(configFile, windowId) {
  const {stdout} = await promisify(execFile)('/usr/bin/python3', [fileURLToPath(new URL('./gamescope_xwayland.py', import.meta.url)), 'focus', String(windowId), configFile], {timeout: 1000, maxBuffer: 4096, env: process.env});
  return JSON.parse(stdout).focused === true;
}

export function inputReply(stdout) {
  const result = JSON.parse(stdout);
  if (result?.ok !== true || result.synchronized !== true) throw Error(result?.error || '隔离EIS未确认输入。');
  // PONG confirms compositor processing, not a game UI outcome.
  return {effect: 2, route: 2, transport: 'gamescope_eis', synchronized: true};
}

export function gamescopeInput(configFile, action, options, guard, launch = spawn) {
  const request = {...action};
  delete request.id;
  const expected = action.op === 'move' ? ['before_move'] : ['before_move', 'before_press'];
  return new Promise((resolve, reject) => {
    const child = launch('/usr/bin/python3', [fileURLToPath(new URL('./gamescope_input.py', import.meta.url)), configFile], {env: process.env, stdio: ['pipe', 'pipe', 'pipe']});
    let buffer = '', total = 0, stderr = '', sequence = 0, permitted = 0, response, denied, failure, closed = false, queue = Promise.resolve();
    let hardTimer;
    const stop = error => {
      if (failure) return;
      failure = error;
      if (closed) return;
      child.kill('SIGTERM');
      hardTimer = setTimeout(() => {if (!closed) child.kill('SIGKILL');}, 350);
    };
    const abort = () => stop(options.signal.reason || Error('隔离输入已取消。'));
    const timer = setTimeout(() => stop(Error('隔离EIS操作超时。')), 3300);
    options.signal.addEventListener('abort', abort, {once: true});
    child.stdin.on('error', () => {}); // Exit/JSON reports any early helper refusal.
    child.stderr.on('data', chunk => {stderr = (stderr + chunk).slice(0, 4097); if (stderr.length > 4096) stop(Error('隔离EIS错误输出过多。'));});
    child.stdout.on('data', chunk => {
      if (closed || failure) return;
      total += chunk.length;
      buffer += chunk.toString('utf8');
      if (total > 8192 || buffer.length > 4096) {stop(Error('隔离EIS响应过大。')); return;}
      while (buffer.includes('\n')) {
        const offset = buffer.indexOf('\n'), line = buffer.slice(0, offset);
        buffer = buffer.slice(offset + 1);
        queue = queue.then(async () => {
          if (failure) return;
          const value = JSON.parse(line);
          if (value && Object.hasOwn(value, 'checkpoint')) {
            if (closed) throw Error('隔离EIS在许可前退出。');
            if (response || denied || Object.keys(value).sort().join(',') !== 'checkpoint,sequence' || value.sequence !== sequence + 1 || value.checkpoint !== expected[sequence]) throw Error('隔离EIS窗口校验阶段无效。');
            sequence += 1;
            const current = await guard();
            if (failure || closed || options.signal.aborted) return;
            if (current?.ready !== true) denied = current || {ready: false, reason: 'window_guard_refused'};
            if (!denied) permitted += 1;
            child.stdin.write(JSON.stringify({permit: !denied, checkpoint: value.checkpoint, sequence}) + '\n');
          } else {
            if (response) throw Error('隔离EIS重复结果。');
            if (value?.ok === true && (sequence !== expected.length || permitted !== expected.length || denied)) throw Error('隔离EIS缺少窗口校验阶段。');
            response = value;
            child.stdin.end();
          }
        }).catch(stop);
      }
    });
    child.once('error', stop);
    child.once('close', code => {
      closed = true;
      clearTimeout(timer); clearTimeout(hardTimer);
      options.signal.removeEventListener('abort', abort);
      queue.finally(() => {
        if (failure) {reject(failure); return;}
        if (denied && code === 1 && response?.refused === true) {resolve(denied); return;}
        if (code !== 0 || buffer || !response) {reject(Error(response?.error || '隔离EIS未正常完成。')); return;}
        try {resolve(inputReply(JSON.stringify(response)));} catch (error) {reject(error);}
      });
    });
    if (options.signal.aborted) abort();
    else child.stdin.write(JSON.stringify(request) + '\n');
  });
}

function validateScreenSize(result, width, height) {
  if (result.isError || result.degraded) throw Error('隔离显示尺寸读取失败。');
  let value;
  for (const text of [result.structuredJson, result.text]) {
    if (!text) continue;
    try {value = JSON.parse(text);} catch {continue;}
    if (value?.width === width && value?.height === height) return;
  }
  throw Error('隔离SDK显示尺寸不匹配。');
}

// SDK 0.28 listWindows has no session field and uses the implicit lifecycle;
// getWindowState uses our explicit label. Keep both private-display scopes live.
// https://github.com/trycua/cua/blob/cua-driver-rs-v0.28.0/libs/cua-driver/rust/crates/cua-driver-core/src/tool.rs
export async function probeSdkSessions(driver, S, session, width, height, options) {
  for (const input of [{}, {session}]) {
    validateScreenSize(await driver.getScreenSize(S.GetScreenSizeInput.new(input), options), width, height);
  }
}

/** One pending stdin read, with cheap session-bound health checks while idle.
 * Probes cannot race input, take screenshots, restart an ended session, or send
 * keys/mouse actions. A failed probe closes the driver and keeps the game alive.
 */
export async function* sessionLines(lines, health, idleMs = 60_000) {
  const iterator = lines[Symbol.asyncIterator]();
  let pending = iterator.next();
  while (true) {
    let timer;
    const tick = new Promise(resolve => {timer = setTimeout(() => resolve(null), idleMs);});
    let item;
    try {item = await Promise.race([pending, tick]);}
    finally {clearTimeout(timer);}
    if (item === null) {await health(); continue;}
    if (item.done) return;
    yield item.value;
    pending = iterator.next();
  }
}

export async function main(configFile) {
  privatePath(configFile); const config = JSON.parse(fs.readFileSync(configFile, 'utf8'));
  privatePath(config.state_dir, true); privatePath(config.authority); privatePath(path.join(config.state_dir, 'runtime'), true);
  assertEnvironment(config);
  const gamescope = config.mode === 'gamescope';
  if (config.mode && !gamescope && config.mode !== 'xephyr') throw Error('未知隔离显示模式。');
  if (!path.isAbsolute(config.sdk_root) || path.dirname(configFile) !== config.state_dir || path.dirname(config.authority) !== config.state_dir) throw Error('隔离文件目录不匹配。');
  if (gamescope) {
    if (!path.isAbsolute(config.ei_runtime || '') || !path.isAbsolute(config.ei_socket || '') || path.dirname(config.ei_socket) !== config.ei_runtime || !Number.isSafeInteger(config.ei_socket_dev) || !Number.isSafeInteger(config.ei_socket_ino)) throw Error('缺少隔离EIS端点配置，请重新启动游戏会话。');
    privatePath(config.ei_runtime, true);
    const endpoint = fs.lstatSync(config.ei_socket);
    if (!endpoint.isSocket() || endpoint.uid !== process.getuid() || endpoint.dev !== config.ei_socket_dev || endpoint.ino !== config.ei_socket_ino) throw Error('隔离EIS端点身份不匹配。');
  }
  const owners = gamescope ? [[config.compositor_pid, config.compositor_start], [config.xwayland_pid, config.xwayland_start]] : [[config.xephyr_pid, config.xephyr_start]];
  for (const [pid, identity] of owners) if (typeof identity !== 'string' || !/^\d+$/.test(identity) || processStart(pid) !== identity) throw Error('隔离显示进程身份不匹配。');
  const lock = fs.readFileSync(`/tmp/.X${config.display.slice(1)}-lock`, 'utf8');
  if (!/^\s*\d+[\s\0]*$/.test(lock) || Number.parseInt(lock, 10) !== owners[0][0]) throw Error('隔离显示锁身份不匹配。');
  const metadata = JSON.parse(fs.readFileSync(path.join(config.sdk_root, 'package.json'), 'utf8'));
  if (metadata.name !== '@trycua/cua-driver' || metadata.version !== '0.28.0') throw Error('需要已安装的Cua Driver 0.28.0。');
  // Native import is deliberately after identity, cookie-file, and no-host-fallback checks.
  const S = await import(pathToFileURL(path.join(config.sdk_root, 'dist/index.js')).href);
  const driver = S.CuaDriver.create(undefined), session = 'fish-game-4348910';
  const lines = readline.createInterface({input: process.stdin, crlfDelay: Infinity});
  let stopping = false, current, sequence = 0;
  const stop = () => {stopping = true; current?.abort(); lines.close();};
  process.once('SIGTERM', stop); process.once('SIGINT', stop);
  lines.once('close', () => {stopping = true; current?.abort();});
  const reply = value => process.stdout.write(JSON.stringify(value) + '\n');
  const check = result => {if (result.isError) throw Error(`隔离驱动拒绝：${result.errorCode || 'unknown'}`); return result;};
  function image(result) {
    const item = result.images?.find(item => item.mimeType === 'image/png');
    if (!item) throw Error('隔离窗口PNG缺失。');
    const png = Buffer.from(item.dataBase64, 'base64');
    if (png.length < 24 || png.toString('hex', 0, 8) !== '89504e470d0a1a0a' || png.readUInt32BE(16) !== config.width || png.readUInt32BE(20) !== config.height) throw Error('隔离截图尺寸不匹配。');
    const file = path.join(config.state_dir, `view-${++sequence % 2}.png`), temporary = path.join(config.state_dir, 'view.tmp');
    fs.writeFileSync(temporary, png, {mode: 0o600, flag: 'wx'}); fs.renameSync(temporary, file);
    return {image_path: file, width: config.width, height: config.height};
  }
  async function observe(options) {
    if (!gamescope) return {result: image(check(await driver.getDesktopState(S.GetDesktopStateInput.new({session}), options)))};
    const selected = selectGameWindow((await driver.listWindows(S.ListWindowsInput.new({onScreenOnly: true}), options)).windows, config.width, config.height);
    if (!selected.ready) return {result: selected};
    const window = selected.window;
    let frame;
    try {frame = await driver.getWindowState(S.GetWindowStateInput.new({pid: window.pid, windowId: window.windowId, session, includeAccessibilityTree: false, includeScreenshot: true, maxDimension: 4096}), options);}
    catch (error) {if (error.inner?.tool === 'get_window_state') return {result: {ready: false, reason: 'game_window_unavailable'}}; throw error;}
    try {validateWindowSnapshot(frame, window, config.width, config.height);}
    catch {return {result: {ready: false, reason: 'game_viewport_mismatch'}};}
    if (processStart(window.pid) !== window.processStart) return {result: {ready: false, reason: 'game_window_identity_changed'}};
    return {window, result: {ready: true, ...image(frame), window: {pid: window.pid, window_id: String(window.windowId), bounds: window.bounds}}};
  }
  try {
    await driver.startSession(S.StartSessionInput.new({session}), {signal: AbortSignal.timeout(2000)});
    let initial;
    if (gamescope) {
      await probeSdkSessions(driver, S, session, config.width, config.height, {signal: AbortSignal.timeout(2000)});
      initial = {ready: false, session_ready: true, reason: 'game_window_missing', width: config.width, height: config.height};
    } else {
      initial = (await observe({signal: AbortSignal.timeout(2000)})).result;
      check(await driver.setAgentCursorEnabled(S.SetAgentCursorEnabledInput.new({session, enabled: true}), {signal: AbortSignal.timeout(2000)}));
    }
    reply({id: 0, ok: true, result: initial});
    // A staged game can sit idle during account/stream setup for hours. Keep
    // its existing SDK session healthy using metadata only, never new input.
    // SDK 0.28 session-bound dispatch refreshes the lifecycle idle clock:
    // https://github.com/trycua/cua/blob/cua-driver-rs-v0.28.0/libs/cua-driver/rust/crates/cua-driver-core/src/session.rs
    const health = async () => {
      if (stopping) return;
      await probeSdkSessions(driver, S, session, config.width, config.height, {signal: AbortSignal.timeout(2000)});
    };
    const ttl = Number(process.env.CUA_DRIVER_RS_SESSION_IDLE_TTL_SECS || 7200);
    const idleMs = Number.isFinite(ttl) && ttl > 0 ? Math.min(60_000, Math.max(100, ttl * 1000 / 3)) : 60_000;
    for await (const line of sessionLines(lines, health, idleMs)) {
      if (stopping) break;
      let id = null;
      try {
        if (Buffer.byteLength(line) > 4096) throw Error('动作参数过大。');
        const action = validateAction(JSON.parse(line), config.width, config.height); id = action.id;
        if (action.op === 'right_click' && !gamescope) throw Error('固定右击只允许已验证的Gamescope EIS会话。');
        current = new AbortController(); const options = {signal: AbortSignal.any([current.signal, AbortSignal.timeout(gamescope ? 4000 : 3000)])};
        const before = gamescope ? await observe(options) : null;
        if (gamescope && (!before.result.ready || action.op === 'observe')) {reply({id, ok: true, result: before.result}); continue;}
        if (gamescope) {
          if (!await focused(configFile, before.window.windowId)) {reply({id, ok: true, result: {ready: false, reason: 'game_window_not_focused'}}); continue;}
          const verified = await windowBeforeInput(async () => (await driver.listWindows(S.ListWindowsInput.new({onScreenOnly: true}), options)).windows, before.window, config.width, config.height);
          if (!verified.ready) {reply({id, ok: true, result: verified}); continue;}
          before.window = verified.window;
        }
        if (gamescope && processStart(before.window.pid) !== before.window.processStart) {reply({id, ok: true, result: {ready: false, reason: 'game_window_identity_changed'}}); continue;}
        let delivery;
        if (gamescope) {
          // EIS is the fixed gamescope input transport. SDK remains observation-only;
          // no XTest retry/fallback follows an uncertain or failed EIS request.
          delivery = await gamescopeInput(configFile, action, options, async () => {
            if (!await focused(configFile, before.window.windowId)) return {ready: false, reason: 'game_window_not_focused'};
            return windowBeforeInput(async () => (await driver.listWindows(S.ListWindowsInput.new({onScreenOnly: true}), options)).windows, before.window, config.width, config.height);
          });
          if (delivery.ready === false) {reply({id, ok: true, result: delivery}); continue;}
        } else {
          const target = S.ActionTarget.Desktop.new({displayId: 'primary'});
          if (action.op === 'move') check(await driver.moveCursor(S.MoveCursorInput.new({target, x: action.x, y: action.y, session}), options));
          if (action.op === 'click') {
            const result = check(await driver.click(S.ClickInput.new({target, position: S.ClickPosition.Coordinates.new({x: action.x, y: action.y}), deliveryMode: S.InputDeliveryMode.Foreground, button: S.ClickButton.Left, count: 1, session}), options));
            if (result.effect === S.ActionEffect.Refused) throw Error('隔离点击被拒绝。');
            delivery = {effect: result.effect, route: result.route};
          }
          if (action.op === 'drag') check(await driver.drag(S.DragInput.new({target, fromX: action.fromX, fromY: action.fromY, toX: action.toX, toY: action.toY, durationMs: BigInt(action.duration_ms ?? 450), steps: 12n, button: S.ClickButton.Left, session}), options));
        }
        if (stopping) break;
        let frameDelay = 80;
        if (gamescope) frameDelay = action.op === 'move' ? 300 : 700;
        if (action.op !== 'observe') await delay(frameDelay, undefined, {signal: options.signal});
        const after = await observe(options);
        if (gamescope && after.window && (after.window.pid !== before.window.pid || after.window.windowId !== before.window.windowId || after.window.processStart !== before.window.processStart)) after.result = {ready: false, reason: 'game_window_identity_changed'};
        if (gamescope && after.window && !await focused(configFile, after.window.windowId)) after.result = {ready: false, reason: 'game_window_not_focused'};
        if (!stopping) reply({id, ok: true, result: {...after.result, delivery}});
      } catch (error) {reply({id, ok: false, error: String(error.inner?.message || error.message || error).slice(0, 300)}); break;}
      finally {current = undefined;}
    }
  } finally {
    stopping = true; lines.close();
    try {await driver.endSession(S.EndSessionInput.new({session}), {signal: AbortSignal.timeout(1500)});}
    finally {try {await driver.shutdown({signal: AbortSignal.timeout(1500)});} finally {if (typeof driver.uniffiDestroy === 'function') driver.uniffiDestroy();}}
  }
}
if (process.argv[1] && pathToFileURL(path.resolve(process.argv[1])).href === import.meta.url) main(process.argv[2]).catch(error => {process.stderr.write(String(error.inner?.message || error.message || error).slice(0, 300) + '\n'); process.exitCode = 1;});
