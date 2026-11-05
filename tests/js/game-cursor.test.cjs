const assert = require('node:assert/strict');
const {test} = require('node:test');
const {pathToFileURL} = require('node:url');
const path = require('node:path');

const adapter = import(pathToFileURL(path.resolve(__dirname, '../../tools/game_cursor.mjs')));

test('right click accepts only one bounded point, never a caller-selected button or keys', async () => {
  const {validateAction} = await adapter;
  const action = {id: 1, op: 'right_click', x: 959, y: 539};
  assert.deepEqual(validateAction(action, 960, 540), action);
  for (const changed of [{x: 960}, {y: -1}, {x: true}, {x: 1.5}, {button: 273}, {keys: ['CTRL']},
    {modifiers: []}, {duration_ms: 100}]) assert.throws(() => validateAction({...action, ...changed}, 960, 540));
});

test('cursor protocol rejects out-of-bounds input, held buttons, files and arbitrary tools', async () => {
  const {validateAction} = await adapter;
  for (const value of [
    {id: 1, op: 'click', x: 960, y: 1}, {id: 1, op: 'move', x: NaN, y: 1},
    {id: 1, op: 'move', x: true, y: 1}, {id: 1, op: 'mouse_down', x: 1, y: 1},
    {id: 1, op: 'click', x: 1, y: 1, button: 'right'},
    {id: 1, op: 'observe', path: '/host/file.png'},
    {id: 1, op: 'drag', fromX: 1, fromY: 1, toX: 2, toY: 2, duration_ms: 2000},
    {id: 0, op: 'observe'}, {id: 1, op: 'shell', command: 'unexpected'},
  ]) assert.throws(() => validateAction(value, 960, 540));
  assert.equal(validateAction({id: 1, op: 'observe'}, 960, 540).op, 'observe');
  assert.equal(validateAction({id: 2, op: 'drag', fromX: 1, fromY: 1, toX: 959, toY: 539, duration_ms: 450}, 960, 540).op, 'drag');
});

test('SDK cannot initialize under inherited host display, Wayland or bus settings', async () => {
  const {assertEnvironment} = await adapter;
  const config = {app_id: 4348910, display: ':199', authority: '/private/authority', state_dir: '/private'};
  const env = {DISPLAY: ':199', XAUTHORITY: '/private/authority', CUA_DRIVER_RS_ENABLE_WAYLAND: '0',
    XDG_SESSION_TYPE: 'x11', NO_AT_BRIDGE: '1', DBUS_SESSION_BUS_ADDRESS: 'unix:path=/private/no-bus', XDG_RUNTIME_DIR: '/private/runtime'};
  assert.doesNotThrow(() => assertEnvironment(config, env));
  for (const changed of [{DISPLAY: ':0'}, {XAUTHORITY: '/host/authority'}, {WAYLAND_DISPLAY: 'wayland-0'},
    {AT_SPI_BUS_ADDRESS: 'host-bus'}, {DBUS_SESSION_BUS_ADDRESS: 'unix:path=/run/user/1000/bus'},
    {CUA_DRIVER_RS_ENABLE_WAYLAND: '1'}, {XDG_RUNTIME_DIR: '/run/user/1000'}]) assert.throws(() => assertEnvironment(config, {...env, ...changed}));
  assert.throws(() => assertEnvironment({...config, app_id: 123}, env));
});

test('gamescope only selects one exact game window with a live owned UID and matching viewport', async () => {
  const {selectGameWindow} = await adapter;
  const own = {pid: 20, windowId: 7n, appName: 'steam_app_4348910', title: 'Probably Stolen',
    bounds: {x: 0, y: 0, width: 960, height: 540}, isOnScreen: true, zIndex: 4n};
  const inspect = pid => pid === 20 ? '12345' : null;
  assert.equal(selectGameWindow([own], 960, 540, inspect).ready, true);
  for (const windows of [[], [own, {...own, windowId: 8n}], [{...own, pid: 21}],
    [{...own, appName: 'another_app'}], [{...own, title: 'Probably Stolen - unknown'}],
    [{...own, bounds: {...own.bounds, x: 1}}], [{...own, bounds: {...own.bounds, width: NaN}}],
    [{...own, zIndex: undefined}], [{...own, minimized: true}],
    [own, {...own, appName: 'dialog', title: 'unknown', windowId: 8n, zIndex: 5n}],
    [own, {...own, appName: 'dialog', title: 'unknown', windowId: 8n, zIndex: undefined}],
  ]) assert.equal(selectGameWindow(windows, 960, 540, inspect).ready, false);
  assert.equal(selectGameWindow([own, {...own, appName: 'background', title: 'background', windowId: 8n, zIndex: 1n}], 960, 540, inspect).ready, true);
});

test('window snapshot binds PID and XID and refuses scaled, stale, or degraded captures', async () => {
  const {validateWindowSnapshot} = await adapter;
  const selected = {pid: 20, windowId: 7n, bounds: {x: 0, y: 0, width: 960, height: 540}};
  const frame = {pid: 20, windowId: 7n, windowBounds: selected.bounds, screenshotFrameValid: true, screenshotWidth: 960, screenshotHeight: 540};
  assert.doesNotThrow(() => validateWindowSnapshot(frame, selected, 960, 540));
  assert.doesNotThrow(() => validateWindowSnapshot({...frame, screenshotFrameValid: undefined}, selected, 960, 540));
  for (const changed of [{pid: 21}, {windowId: 8n}, {screenshotFrameValid: false}, {degraded: true},
    {windowBounds: {...selected.bounds, y: 1}}, {screenshotWidth: 480}, {screenshotScale: .5}]) {
    assert.throws(() => validateWindowSnapshot({...frame, ...changed}, selected, 960, 540));
  }
});

test('input re-enumerates after screenshot and blocks a newly appeared dialog or replaced XID', async () => {
  const {windowBeforeInput} = await adapter;
  const game = {pid: 20, windowId: 7n, appName: 'steam_app_4348910', title: 'Probably Stolen', bounds: {x: 0, y: 0, width: 960, height: 540}, isOnScreen: true, zIndex: 4n};
  const expected = {...game, processStart: '12345'};
  const inspect = () => '12345';
  assert.equal((await windowBeforeInput(async () => [game], expected, 960, 540, inspect)).ready, true);
  const dialog = {...game, windowId: 8n, title: 'unknown dialog', zIndex: 5n};
  assert.equal((await windowBeforeInput(async () => [game, dialog], expected, 960, 540, inspect)).reason, 'window_occluded');
  assert.equal((await windowBeforeInput(async () => [{...game, windowId: 9n}], expected, 960, 540, inspect)).reason, 'game_window_identity_changed');
});

test('EIS protocol requires explicit synchronized success and keeps game outcome unconfirmed', async () => {
  const {inputReply} = await adapter;
  assert.deepEqual(inputReply('{"ok":true,"synchronized":true}'), {effect: 2, route: 2, transport: 'gamescope_eis', synchronized: true});
  for (const value of ['{}', '{"ok":true}', '{"ok":false,"error":"EIS disconnected"}', 'not-json']) assert.throws(() => inputReply(value));
});

function fakeEISChild({duringHandshake, duringHover} = {}) {
  const {EventEmitter} = require('node:events');
  const {PassThrough} = require('node:stream');
  const child = new EventEmitter();
  child.stdin = new PassThrough(); child.stdout = new PassThrough(); child.stderr = new PassThrough();
  child.permits = []; child.inputs = []; let received = '', started = false;
  const finish = (value, code) => {child.stdout.write(JSON.stringify(value) + '\n'); queueMicrotask(() => child.emit('close', code));};
  child.kill = () => {queueMicrotask(() => child.emit('close', 1)); return true;};
  child.stdin.on('data', chunk => {
    received += chunk;
    while (received.includes('\n')) {
      const split = received.indexOf('\n'), value = JSON.parse(received.slice(0, split)); received = received.slice(split + 1);
      if (!started) {
        child.request = value; started = true; duringHandshake?.();
        child.stdout.write('{"checkpoint":"before_move","sequence":1}\n');
      } else {
        child.permits.push(value);
        if (!value.permit) finish({ok: false, refused: true, error: 'window refused'}, 1);
        else if (value.checkpoint === 'before_move') {
          child.inputs.push('move'); duringHover?.();
          child.stdout.write('{"checkpoint":"before_press","sequence":2}\n');
        } else {child.inputs.push('press'); finish({ok: true, synchronized: true}, 0);}
      }
    }
  });
  return child;
}

test('popup appearing during EIS handshake or hover blocks the pending button', async () => {
  const {gamescopeInput, windowBeforeInput} = await adapter;
  const game = {pid: 20, windowId: 7n, appName: 'steam_app_4348910', title: 'Probably Stolen', bounds: {x: 0, y: 0, width: 960, height: 540}, isOnScreen: true, zIndex: 4n};
  const expected = {...game, processStart: '12345'}, popup = {...game, windowId: 8n, title: 'unknown popup', zIndex: 5n};
  for (const phase of ['duringHandshake', 'duringHover']) for (const op of ['click', 'right_click']) {
    let windows = [game];
    const child = fakeEISChild({[phase]: () => {windows = [game, popup];}});
    const result = await gamescopeInput('/private/session.json', {id: 1, op, x: 809, y: 448}, {signal: AbortSignal.timeout(1000)}, () => windowBeforeInput(async () => windows, expected, 960, 540, () => '12345'), () => child);
    assert.equal(result.reason, 'window_occluded');
    assert.ok(!child.inputs.includes('press'));
    assert.equal(child.permits.at(-1).permit, false);
  }
});

test('EIS transport needs both fresh guard permits and never accepts an extra checkpoint', async () => {
  const {gamescopeInput} = await adapter;
  for (const op of ['click', 'right_click']) {
    const child = fakeEISChild(); let guards = 0;
    const value = await gamescopeInput('/private/session.json', {id: 1, op, x: 809, y: 448}, {signal: AbortSignal.timeout(1000)}, async () => {guards++; return {ready: true};}, () => child);
    assert.equal(guards, 2); assert.deepEqual(child.inputs, ['move', 'press']);
    assert.deepEqual(child.request, {op, x: 809, y: 448});
    assert.equal(value.transport, 'gamescope_eis');
  }
  const broken = fakeEISChild();
  broken.stdin.removeAllListeners('data');
  broken.stdin.on('data', () => broken.stdout.write('{"checkpoint":"arbitrary_tool","sequence":1}\n'));
  await assert.rejects(gamescopeInput('/private/session.json', {id: 2, op: 'click', x: 809, y: 448}, {signal: AbortSignal.timeout(1000)}, async () => assert.fail('unexpected helper output must not ask for a guard'), () => broken), /阶段无效/);
});

test('helper success emitted before receiving a permit is rejected', async () => {
  const {gamescopeInput} = await adapter;
  const child = fakeEISChild();
  child.stdin.removeAllListeners('data');
  child.stdin.on('data', () => {
    child.stdout.write('{"checkpoint":"before_move","sequence":1}\n{"ok":true,"synchronized":true}\n');
    queueMicrotask(() => child.emit('close', 0));
  });
  await assert.rejects(gamescopeInput('/private/session.json', {id: 1, op: 'move', x: 100, y: 100}, {signal: AbortSignal.timeout(1000)}, () => new Promise(resolve => setImmediate(() => resolve({ready: true}))), () => child), /缺少窗口校验阶段/);
});

test('idle game session performs only serialized health probes and stops at EOF', async () => {
  const {sessionLines} = await adapter;
  let next, calls = 0, probes = 0, busy = false;
  const source = {[Symbol.asyncIterator]() {return {next() {calls++; return new Promise(resolve => {next = resolve;});}};}};
  const iterator = sessionLines(source, async () => {
    assert.equal(busy, false); busy = true;
    await new Promise(resolve => setTimeout(resolve, 2));
    probes++; busy = false;
    if (probes === 2) next({done: false, value: 'queued-input'});
  }, 5);
  assert.deepEqual(await iterator.next(), {done: false, value: 'queued-input'});
  assert.equal(calls, 1); // A timeout must not consume/lose a pending input line.
  const end = iterator.next();
  await new Promise(resolve => setImmediate(resolve));
  next({done: true});
  assert.deepEqual(await end, {done: true, value: undefined});
  const stoppedAt = probes;
  await new Promise(resolve => setTimeout(resolve, 15));
  assert.equal(probes, stoppedAt);
});

test('an expired game session fails closed without restarting or replaying input', async () => {
  const {sessionLines} = await adapter;
  let probes = 0;
  const source = {[Symbol.asyncIterator]() {return {next: () => new Promise(() => {})};}};
  const iterator = sessionLines(source, async () => {probes++; throw Error('session-ended');}, 1);
  await assert.rejects(iterator.next(), /session-ended/);
  assert.equal(probes, 1);
  assert.deepEqual(await iterator.next(), {done: true, value: undefined});
});

test('idle SDK probes keep both implicit listing and explicit capture sessions active without input or revival', async () => {
  const {probeSdkSessions} = await adapter;
  const seen=[];
  const driver=new Proxy({async getScreenSize(input) {
    seen.push(input);return {isError:false,structuredJson:JSON.stringify({width:1280,height:720})};
  }},{get(target,key){assert.equal(key,'getScreenSize','metadata health must not capture, start sessions or send input');return target[key];}});
  const S={GetScreenSizeInput:{new:input=>input}};
  await probeSdkSessions(driver,S,'owned-explicit',1280,720,{signal:AbortSignal.timeout(1000)});
  assert.deepEqual(seen,[{}, {session:'owned-explicit'}]);
});

test('either SDK metadata scope failing closes health without restarting or retrying', async () => {
  const {probeSdkSessions} = await adapter;
  const S={GetScreenSizeInput:{new:input=>input}};
  for (const failingScope of ['implicit','explicit']) {
    let calls=0;
    const driver={async getScreenSize(input){calls++;if((input.session?'explicit':'implicit')===failingScope)throw Error('session-ended');return {isError:false,text:'{"width":1280,"height":720}'};}};
    await assert.rejects(probeSdkSessions(driver,S,'owned-explicit',1280,720,{}),/session-ended/);
    assert.equal(calls,failingScope==='implicit'?1:2);
  }
});
