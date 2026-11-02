"""One runtime inventory for the supplied skin; original model files stay intact."""
import json
from pathlib import Path

from project_paths import ROOT
MODEL_DIR = ROOT / 'Live2D/live2d-model/DeepSeekChan'
MODEL_FILE = '大肥鱼.model3.json'
MODEL_URL = '/Live2D/live2d-model/DeepSeekChan/' + MODEL_FILE
PERFORMANCES = {'welcome': '欢迎', 'happy': '开心', 'confused': '疑惑', 'sad': '失落'}


def effect_payload(catalogs, actor, kind, name=''):
    """Validate both management interfaces against the same model inventory."""
    if actor not in catalogs or catalogs[actor].get('error'):
        raise ValueError('请先选择可用角色。')
    if kind == 'reset':
        command = 'live2d:reset'
    else:
        if kind == 'performance':
            choices = PERFORMANCES
        elif kind in ('expression', 'clear', 'motion'):
            key = 'motions' if kind == 'motion' else 'expressions'
            choices = [entry['name'] for entry in catalogs[actor][key]]
        else:
            raise ValueError('不支持此控制类型。')
        if name not in choices:
            raise ValueError('请选择有效的动作、表情或表演状态。')
        command = f'live2d:{kind}:{name}'
    return {'name': command, 'actor': actor}


def _read_asset(directory, path):
    if not path.resolve().is_relative_to(directory):
        raise ValueError('asset outside model directory')
    return json.loads(path.read_text(encoding='utf-8-sig'))


def _expression_control(name, data):
    return {'name': name, 'parameters': [parameter['Id'] for parameter in data['Parameters']],
            'values': data['Parameters'], 'fadeIn': data.get('FadeInTime', .25),
            'fadeOut': data.get('FadeOutTime', .25)}


def model_profile(directory=MODEL_DIR):
    directory = Path(directory).resolve()
    profile = _read_asset(directory, directory / MODEL_FILE)
    references = profile['FileReferences']
    controls = {'expressions': [], 'motions': []}
    expressions, motions = [], []
    for path in sorted((directory / 'Exp3').glob('*.exp3.json')):
        data = _read_asset(directory, path)
        name = path.name.removesuffix('.exp3.json')
        expressions.append({'Name': name, 'File': path.relative_to(directory).as_posix()})
        controls['expressions'].append(_expression_control(name, data))
    for path in sorted((directory / 'Animation').glob('*.motion3.json')):
        data = _read_asset(directory, path)
        name = path.name.removesuffix('.motion3.json')
        motions.append({'File': path.relative_to(directory).as_posix(), 'FadeInTime': .15, 'FadeOutTime': .15})
        controls['motions'].append({'name': name, 'group': 'Actions', 'index': len(motions) - 1,
                                    'parameters': [c['Id'] for c in data['Curves']],
                                    'duration': data.get('Meta', {}).get('Duration', 0)})
    references['Expressions'] = expressions
    references['Motions'] = {'Actions': motions}
    idle = next((m for m in motions if m['File'] == 'Animation/IDLE.motion3.json'), None)
    if idle:
        references['Motions']['Idle'] = [idle]
    profile['LocalControls'] = controls
    return profile


def whale_profile():
    """Expose existing clips and their declared prop/slot requirements."""
    directory = (ROOT / 'Live2D/live2d-model/DSWhale').resolve()
    profile = _read_asset(directory, directory / 'DSWhale.model3.json')
    manifest = directory / 'pet.json'
    settings = _read_asset(directory, manifest).get('live2d', {}) if manifest.exists() else {}
    controls = {'expressions': [], 'motions': [], 'aliases': {}}
    expression_rules, motion_rules = {}, {}
    for slot in settings.get('expressionSlots', []):
        for option in slot.get('options', []):
            rule = {'slot': slot['id']}
            for key in ('requires', 'conflicts', 'clears', 'pairs', 'breaks'):
                if key in option:
                    rule[key] = option[key]
            members = option.get('expressions', [])
            for index, name in enumerate(members):
                member_rule = rule
                if index:
                    requires = list(dict.fromkeys([*rule.get('requires', []), members[0]]))
                    member_rule = {**rule, 'layer': True, 'requires': requires}
                expression_rules.setdefault(name, member_rule)
            if len(option.get('expressions', [])) == 1:
                controls['aliases'][option['label']] = option['expressions'][0]
            if 'motion' in option:
                motion_rules[option['motion']] = {**rule, 'name': option['label']}
    for entry in profile['FileReferences'].get('Expressions', []):
        data = _read_asset(directory, directory / entry['File'])
        controls['expressions'].append({**_expression_control(entry['Name'], data),
                                        **expression_rules.get(entry['Name'], {})})
    labels = {'Idle': '待机', 'Hammer': '重锤出击', 'SprayWater': '鲸鱼喷水'}
    for group, clips in profile['FileReferences'].get('Motions', {}).items():
        rule = motion_rules.get(group, {})
        name = rule.get('name', labels.get(group, group))
        guards = settings.get('motionGuards', {}).get(group, {})
        requires = list(rule.get('requires', []))
        for alternatives in guards.values():
            if alternatives and not any(label in requires for label in alternatives):
                requires.append(alternatives[0])
        options = settings.get('motionOptions', {}).get(group, {})
        for index, clip in enumerate(clips):
            data = _read_asset(directory, directory / clip['File'])
            controls['motions'].append({**rule, 'name': name if index == 0 else f'{name} · {index + 1}',
                                        'group': group, 'index': index,
                                        'parameters': [curve['Id'] for curve in data['Curves']],
                                        'duration': data.get('Meta', {}).get('Duration', 0),
                                        'requires': requires, 'guards': guards,
                                        **{key: options[key] for key in ('preset', 'holdParams') if key in options}})
    profile['LocalControls'] = controls
    return profile
