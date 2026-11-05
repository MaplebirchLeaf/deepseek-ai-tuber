"""Compare local OBS stage CPU/memory by frame rate, source resolution or textures.

Only reloads the existing local browser source, restores input and scene geometry
on exit, and refuses active streaming/recording. Do not start outputs during a
comparison: abort recovery itself refreshes the source but never stops outputs.
Never generates speech or model replies.
"""
import argparse
import asyncio
import base64
import json
import math
import os
from pathlib import Path
import re
import statistics
import sys
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.obs_local import LOCAL_ENCODED_PROFILE, OBS


def snapshot():
    rows = {}
    for folder in Path('/proc').iterdir():
        if not folder.name.isdigit():
            continue
        try:
            raw = (folder / 'stat').read_text()
            comm = raw[raw.index('(') + 1:raw.rindex(')')]
            if comm not in ('obs', 'obs-browser-pag'):
                continue
            fields = raw[raw.rindex(')') + 2:].split()
            rows[(int(folder.name), fields[19])] = (comm, int(fields[11]) + int(fields[12]))
        except (OSError, ValueError, IndexError):
            continue
    return rows


def delta(before, after, elapsed):
    cpu = {'obs': 0, 'obs_cef': 0}
    for key, (comm, ticks) in after.items():
        if key in before:
            cpu['obs' if comm == 'obs' else 'obs_cef'] += max(0, ticks - before[key][1])
    return {group: round(ticks / os.sysconf('SC_CLK_TCK') / elapsed * 100, 3)
            for group, ticks in cpu.items()}


def memory_snapshot(proc=Path('/proc')):
    """Read OBS rollups; only retain the allowlisted CEF process type, never argv."""
    groups, processes, unreadable = {}, [], []
    for (pid, _), (comm, _) in snapshot().items():
        folder = proc / str(pid)
        try:
            role = 'obs'
            if comm != 'obs':
                with (folder / 'cmdline').open('rb') as stream:
                    # Flatpak CEF can flatten argv into one space-separated entry.
                    kinds = set(re.findall(rb'(?:^|[\s\x00])--type=([^\s\x00]+)', stream.read(16384)))
                kind = kinds.pop() if len(kinds) == 1 else b''
                role = {b'renderer': 'cef_renderer', b'gpu-process': 'cef_gpu',
                        b'utility': 'cef_utility'}.get(kind, 'cef_other')
            values = {}
            for line in (folder / 'smaps_rollup').read_text().splitlines():
                key, _, value = line.partition(':')
                if key in ('Rss', 'Pss'):
                    values[key] = int(value.split()[0])
            row = {'pid': pid, 'role': role, 'rss_kib': values['Rss'], 'pss_kib': values['Pss']}
            processes.append(row)
            group = groups.setdefault(role, {'processes': 0, 'rss_kib': 0, 'pss_kib': 0})
            group['processes'] += 1
            for metric in ('rss_kib', 'pss_kib'):
                group[metric] += row[metric]
        except (OSError, ValueError, IndexError, KeyError):
            unreadable.append(pid)
    return {'groups': groups, 'processes': processes, 'unreadable_pids': unreadable}


SOURCE = '主播画面'
TRANSFORM_KEYS = ('positionX', 'positionY', 'rotation', 'scaleX', 'scaleY', 'alignment',
                  'boundsType', 'boundsAlignment', 'boundsWidth', 'boundsHeight',
                  'cropLeft', 'cropRight', 'cropTop', 'cropBottom')


def writable_transform(transform):
    result = {key: transform[key] for key in TRANSFORM_KEYS if key in transform}
    # OBS returns zero-sized inactive bounds, but its setter rejects those zeros.
    # Omit them instead of changing otherwise-unused saved bounds to 1 pixel.
    if transform.get('boundsType', 'OBS_BOUNDS_NONE') == 'OBS_BOUNDS_NONE':
        for key in ('boundsWidth', 'boundsHeight'):
            if result.get(key) == 0:
                result.pop(key)
    return result


def dimensions(settings, width='width', height='height'):
    values = (settings.get(width), settings.get(height))
    if any(type(value) not in (int, float) or not math.isfinite(value)
           or not 1 <= value <= 16384 or int(value) != value for value in values):
        raise RuntimeError('浏览器源和 OBS 输出必须提供有效的整数宽高。')
    return tuple(map(int, values))


def resolution_transform(original, native, target):
    if native[0] * target[1] != native[1] * target[0]:
        raise RuntimeError('浏览器源与 OBS 输出宽高比不同，未修改画面。')
    if target[0] * target[1] >= native[0] * native[1]:
        raise RuntimeError('OBS 输出像素未小于当前浏览器源，无需测试降低分辨率。')
    if original.get('boundsType', 'OBS_BOUNDS_NONE') != 'OBS_BOUNDS_NONE' or any(
            original.get(key, 0) != 0 for key in ('cropLeft', 'cropRight', 'cropTop', 'cropBottom')):
        raise RuntimeError('仅测试无裁剪、无 bounds 的舞台，以保持原画布几何。')
    result = writable_transform(original)
    for key in ('scaleX', 'scaleY'):
        value = original.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or not value:
            raise RuntimeError('舞台缩放值无效，未修改画面。')
        result[key] = value * native[0] / target[0]
    return result


def matches(actual, expected, keys):
    for key in keys:
        if key not in expected:
            continue
        value, reference = actual.get(key), expected[key]
        if type(reference) in (int, float):
            if type(value) not in (int, float) or not math.isclose(value, reference, rel_tol=1e-6, abs_tol=1e-4):
                return False
        elif value != reference:
            return False
    return True


async def require_idle(obs):
    if (await obs.call('GetProfileList'))['currentProfileName'] not in ('DFYLocal', LOCAL_ENCODED_PROFILE):
        raise RuntimeError('请先使用 DFYLocal 或伴侣本地采集的本地配置。')
    if (await obs.call('GetStreamStatus'))['outputActive'] or (await obs.call('GetRecordStatus'))['outputActive']:
        raise RuntimeError('已有推流或录制，未开始或继续测试。')
    outputs = (await obs.call('GetOutputList')).get('outputs')
    if not isinstance(outputs, list) or any(row.get('outputActive') is not False for row in outputs):
        raise RuntimeError('OBS 输出未停止或状态未知，未开始或继续测试。')


async def restore(obs, original, item, transform, result):
    errors = []
    # Either restoration must still be attempted when the other one fails.
    try:
        try:
            await obs.call('SetInputSettings', {'inputName': SOURCE, 'inputSettings': original, 'overlay': False})
        except Exception:
            errors.append('输入设置恢复请求失败')
    finally:
        try:
            await obs.call('SetSceneItemTransform', {**item, 'sceneItemTransform': writable_transform(transform)})
        except Exception:
            errors.append('场景变换恢复请求失败')
    restored = {'input_settings': False, 'scene_item_transform': False}
    # CEF source dimensions may settle asynchronously after its settings change.
    for _ in range(10):
        try:
            current = (await obs.call('GetInputSettings', {'inputName': SOURCE}))['inputSettings']
            restored['input_settings'] = current == original
        except Exception:
            pass
        try:
            current = (await obs.call('GetSceneItemTransform', item))['sceneItemTransform']
            restored['scene_item_transform'] = matches(current, transform, (*TRANSFORM_KEYS, 'width', 'height', 'sourceWidth', 'sourceHeight'))
        except Exception:
            pass
        if all(restored.values()):
            break
        await asyncio.sleep(.2)
    result['restoration'] = {**restored, 'errors': errors}
    if errors or not all(restored.values()):
        raise RuntimeError('OBS 恢复未通过核验；原设置已记录在输出文件，请检查后再使用。')


async def compare(seconds, warmup, output, comparison='fps'):
    if comparison not in ('fps', 'resolution', 'textures'):
        raise ValueError('comparison must be fps, resolution or textures')
    result = {'method': 'OBS source reload; ABBA; /proc CPU ticks; 100% = one logical CPU',
              'comparison': comparison, 'model_requests': 0, 'tts_requests': 0, 'seconds_per_run': seconds,
              'warmup_seconds': warmup, 'runs': [],
              'limitations': ['Short local idle stage sample; not streaming or encoding under load.',
                              'All OBS/CEF processes included; other system workload can add noise.',
                              'Memory is a point-in-time rollup, not peak; summed RSS double-counts shared pages.',
                              'CEF type is an allowlisted --type value; unreadable rollups are reported, not zeroed.']}
    async with OBS() as obs:
        await require_idle(obs)
        source = await obs.call('GetInputSettings', {'inputName': SOURCE})
        if source.get('inputKind') != 'browser_source':
            raise RuntimeError('仅测试原项目 browser_source 舞台。')
        original = source['inputSettings']
        parsed = urlsplit(original.get('url', ''))
        if parsed.hostname != '127.0.0.1' or parsed.path not in ('/Live2D/stage-portrait.html', '/Live2D/stage-landscape.html'):
            raise RuntimeError('只允许测试当前本机舞台页面。')
        query = dict(parse_qsl(parsed.query))
        modes = {'fps': ('dual30', 'balanced'), 'resolution': ('source_native', 'output_matched'),
                 'textures': ('original', '2048')}[comparison]
        scene = (await obs.call('GetCurrentProgramScene'))['currentProgramSceneName']
        identifier = (await obs.call('GetSceneItemId', {'sceneName': scene, 'sourceName': SOURCE}))['sceneItemId']
        item = {'sceneName': scene, 'sceneItemId': identifier}
        transform = (await obs.call('GetSceneItemTransform', item))['sceneItemTransform']
        native = dimensions(original)
        target, scaled = native, writable_transform(transform)
        if comparison == 'resolution':
            target = dimensions(await obs.call('GetVideoSettings'), 'outputWidth', 'outputHeight')
            scaled = resolution_transform(transform, native, target)
        elif comparison == 'fps':
            query.pop('render_fps', None)
        result['original'] = {'input_settings': original, 'scene_item': item, 'transform': transform}
        result['conditions'] = {modes[0]: {'source_dimensions': native}, modes[1]: {'source_dimensions': target}}
        output.parent.mkdir(parents=True, exist_ok=True)
        def report():
            output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        report()  # Persist the recovery settings before making a source change.
        try:
            for number, mode in enumerate((modes[0], modes[1], modes[1], modes[0])):
                await require_idle(obs)
                phase = {**query, 'cpu_sample': str(time.time_ns())}
                if comparison == 'fps' and mode == 'dual30':
                    phase['render_fps'] = '30'
                if comparison == 'textures':
                    phase['texture_limit'] = mode
                url = urlunsplit(parsed._replace(query=urlencode(phase)))
                settings = {'url': url}
                expected_size = native if mode == modes[0] else target
                expected_transform = writable_transform(transform) if mode == modes[0] else scaled
                if comparison == 'resolution':
                    settings.update(width=expected_size[0], height=expected_size[1])
                await obs.call('SetInputSettings', {'inputName': SOURCE, 'inputSettings': settings})
                if comparison == 'resolution':
                    await obs.call('SetSceneItemTransform', {**item, 'sceneItemTransform': expected_transform})
                await asyncio.sleep(warmup)
                await require_idle(obs)
                current = (await obs.call('GetInputSettings', {'inputName': SOURCE}))['inputSettings']
                geometry = (await obs.call('GetSceneItemTransform', item))['sceneItemTransform']
                if dimensions(current) != expected_size or not matches(geometry, transform, ('positionX', 'positionY', 'rotation', 'width', 'height', 'alignment')):
                    raise RuntimeError('浏览器源实际宽高或舞台几何未稳定，停止测试。')
                memory_before = memory_snapshot()
                before, start = snapshot(), time.monotonic()
                await asyncio.sleep(seconds)
                measured = delta(before, snapshot(), time.monotonic() - start)
                memory_after = memory_snapshot()
                await require_idle(obs)
                row = {'run': number + 1, 'mode': mode, 'cpu_one_core_pct': measured,
                       'memory_before': memory_before, 'memory_after': memory_after,
                       'source_dimensions': dimensions(current), 'scene_item_transform': geometry}
                if comparison == 'textures':
                    image = await obs.call('GetSourceScreenshot', {'sourceName': SOURCE, 'imageFormat': 'png',
                        'imageWidth': native[0], 'imageHeight': native[1]})
                    prefix = 'data:image/png;base64,'
                    if not image.get('imageData', '').startswith(prefix):
                        raise RuntimeError('OBS 舞台截图不是 PNG，停止测试。')
                    png = base64.b64decode(image['imageData'][len(prefix):], validate=True)
                    if not png.startswith(b'\x89PNG\r\n\x1a\n'):
                        raise RuntimeError('OBS 舞台截图无效，停止测试。')
                    screenshot = output.with_name(f'{output.stem}.{mode}.{number + 1}.png')
                    screenshot.write_bytes(png)
                    row['screenshot'] = screenshot.name
                result['runs'].append(row)
                print(json.dumps(result['runs'][-1]), flush=True)
                report()
        finally:
            try:
                await restore(obs, original, item, transform, result)
            finally:
                report()
        result['mean_cpu_one_core_pct'] = {
            mode: {group: round(statistics.mean(row['cpu_one_core_pct'][group]
                        for row in result['runs'] if row['mode'] == mode), 3)
                   for group in ('obs', 'obs_cef')}
            for mode in modes}
        roles = sorted({role for row in result['runs'] for role in row['memory_after']['groups']})
        result['mean_memory_kib'] = {
            mode: {role: {metric: round(statistics.mean(row['memory_after']['groups'][role][metric]
                            for row in result['runs'] if row['mode'] == mode and role in row['memory_after']['groups']), 1)
                         for metric in ('rss_kib', 'pss_kib')}
                   for role in roles if any(row['mode'] == mode and role in row['memory_after']['groups'] for row in result['runs'])}
            for mode in modes}
        result['stream_active'] = (await obs.call('GetStreamStatus'))['outputActive']
        result['record_active'] = (await obs.call('GetRecordStatus'))['outputActive']
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(str(output.resolve()), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--comparison', choices=('fps', 'resolution', 'textures'), default='fps',
        help='fps: dual30 与默认对比；resolution: 当前源与 OBS 输出尺寸对比；textures: 原 atlas 与 2048 对比并截图。')
    parser.add_argument('--seconds', type=int, default=12, choices=range(5, 61), metavar='5..60')
    parser.add_argument('--warmup', type=int, choices=range(3, 16), metavar='3..15',
        help='预热秒数；textures 默认10，其它默认5。')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    output = args.output or ROOT / f'.local/perf/obs-stage-{args.comparison}.json'
    warmup = args.warmup if args.warmup is not None else (10 if args.comparison == 'textures' else 5)
    asyncio.run(compare(args.seconds, warmup, output, args.comparison))
