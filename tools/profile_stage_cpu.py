"""Compare local OBS stage CPU by frame rate or browser-source resolution.

Only reloads the existing local browser source, restores input and scene geometry
on exit, and refuses active streaming/recording. Do not start outputs during a
comparison: abort recovery itself refreshes the source but never stops outputs.
Never generates speech or model replies.
"""
import argparse
import asyncio
import json
import math
import os
from pathlib import Path
import statistics
import sys
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.obs_local import OBS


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
    if (await obs.call('GetProfileList'))['currentProfileName'] != 'DFYLocal':
        raise RuntimeError('请先使用 DFYLocal 本地配置。')
    if (await obs.call('GetStreamStatus'))['outputActive'] or (await obs.call('GetRecordStatus'))['outputActive']:
        raise RuntimeError('已有推流或录制，未开始或继续测试。')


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
    if comparison not in ('fps', 'resolution'):
        raise ValueError('comparison must be fps or resolution')
    result = {'method': 'OBS source reload; ABBA; /proc CPU ticks; 100% = one logical CPU',
              'comparison': comparison, 'model_requests': 0, 'tts_requests': 0, 'seconds_per_run': seconds,
              'warmup_seconds': warmup, 'runs': [],
              'limitations': ['Short local idle stage sample; not streaming or encoding under load.',
                              'All OBS/CEF processes included; other system workload can add noise.']}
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
        modes = ('dual30', 'balanced') if comparison == 'fps' else ('source_native', 'output_matched')
        scene = (await obs.call('GetCurrentProgramScene'))['currentProgramSceneName']
        identifier = (await obs.call('GetSceneItemId', {'sceneName': scene, 'sourceName': SOURCE}))['sceneItemId']
        item = {'sceneName': scene, 'sceneItemId': identifier}
        transform = (await obs.call('GetSceneItemTransform', item))['sceneItemTransform']
        native = dimensions(original)
        target, scaled = native, writable_transform(transform)
        if comparison == 'resolution':
            target = dimensions(await obs.call('GetVideoSettings'), 'outputWidth', 'outputHeight')
            scaled = resolution_transform(transform, native, target)
        else:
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
                before, start = snapshot(), time.monotonic()
                await asyncio.sleep(seconds)
                measured = delta(before, snapshot(), time.monotonic() - start)
                await require_idle(obs)
                result['runs'].append({'run': number + 1, 'mode': mode, 'cpu_one_core_pct': measured,
                    'source_dimensions': dimensions(current), 'scene_item_transform': geometry})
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
        result['stream_active'] = (await obs.call('GetStreamStatus'))['outputActive']
        result['record_active'] = (await obs.call('GetRecordStatus'))['outputActive']
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(str(output.resolve()), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--comparison', choices=('fps', 'resolution'), default='fps',
        help='fps: dual30 与 30/15 默认对比；resolution: 当前源尺寸与同宽高比 OBS 输出尺寸对比（无裁剪/bounds）。')
    parser.add_argument('--seconds', type=int, default=12, choices=range(5, 61), metavar='5..60')
    parser.add_argument('--warmup', type=int, default=5, choices=range(3, 16), metavar='3..15')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    output = args.output or ROOT / f'.local/perf/obs-stage-{args.comparison}.json'
    asyncio.run(compare(args.seconds, args.warmup, output, args.comparison))
