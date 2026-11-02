import json

import pytest

from utils.live2d_assets import model_profile, whale_profile


def test_profile_registers_assets_without_changing_original(tmp_path):
    original = {'Version': 3, 'FileReferences': {'Moc': '大肥鱼.moc3'}}
    (tmp_path / '大肥鱼.model3.json').write_text(json.dumps(original))
    (tmp_path / 'Exp3').mkdir()
    expression_source = {'Parameters': [{'Id': 'key7', 'Value': 1, 'Blend': 'Add'}], 'PrivateNote': 'not part of runtime control'}
    (tmp_path / 'Exp3/脸红.exp3.json').write_text(json.dumps(expression_source))
    (tmp_path / 'Animation').mkdir()
    for name in ['IDLE', '默认手切举手']:
        (tmp_path / f'Animation/{name}.motion3.json').write_text(json.dumps({'Curves': [{'Id': 'Movement2'}]}))
    profile = model_profile(tmp_path)
    assert profile['FileReferences']['Moc'] == '大肥鱼.moc3'
    assert profile['FileReferences']['Expressions'] == [{'Name': '脸红', 'File': 'Exp3/脸红.exp3.json'}]
    assert profile['FileReferences']['Motions']['Idle'][0]['File'] == 'Animation/IDLE.motion3.json'
    assert len(profile['FileReferences']['Motions']['Actions']) == 2
    assert profile['LocalControls']['expressions'][0]['parameters'] == ['key7']
    expression = profile['LocalControls']['expressions'][0]
    assert expression['values'] == [{'Id': 'key7', 'Value': 1, 'Blend': 'Add'}]
    assert expression['fadeIn'] == expression['fadeOut'] == .25
    assert 'PrivateNote' not in expression
    assert [(motion['group'], motion['index']) for motion in profile['LocalControls']['motions']] == [('Actions', 0), ('Actions', 1)]
    assert json.loads((tmp_path / '大肥鱼.model3.json').read_text()) == original
    assert json.loads((tmp_path / 'Exp3/脸红.exp3.json').read_text()) == expression_source


def test_profile_rejects_asset_symlinks_outside_model(tmp_path):
    model = tmp_path / 'model'
    model.mkdir()
    (model / '大肥鱼.model3.json').write_text('{"FileReferences":{}}')
    (model / 'Exp3').mkdir()
    private = tmp_path / 'private.json'
    private.write_text('{"Parameters":[]}')
    (model / 'Exp3/not-model.exp3.json').symlink_to(private)
    with pytest.raises(ValueError, match='outside'):
        model_profile(model)


@pytest.fixture
def whale_assets(tmp_path, monkeypatch):
    import utils.live2d_assets as assets
    monkeypatch.setattr(assets, 'ROOT', tmp_path)
    directory = tmp_path / 'Live2D/live2d-model/DSWhale'
    directory.mkdir(parents=True)
    profile = {'FileReferences': {'Expressions': [
        {'Name': '蛋包饭', 'File': 'rice.exp3.json'},
        {'Name': '问号', 'File': 'question.exp3.json'},
    ], 'Motions': {
        'Idle': [{'File': 'idle.motion3.json'}],
        'Ketchup': [{'File': 'ketchup.motion3.json'}],
        'Selfie': [{'File': 'selfie.motion3.json'}, {'File': 'selfie2.motion3.json'}],
    }}}
    for name, key in [('rice', 'rice'), ('question', 'symbol')]:
        (directory / f'{name}.exp3.json').write_text(json.dumps({'Parameters': [{'Id': key, 'Value': 1, 'Blend': 'Overwrite'}],
                                                               'FadeInTime': .4, 'FadeOutTime': .1,
                                                               'PrivateNote': 'not part of runtime control'}))
    for name in ('idle', 'ketchup', 'selfie', 'selfie2'):
        (directory / f'{name}.motion3.json').write_text(json.dumps({'Curves': [{'Id': 'hand'}]}))
    (directory / 'DSWhale.model3.json').write_text(json.dumps(profile))
    manifest = {'live2d': {'expressionSlots': [
        {'id': 'lhand', 'options': [{'label': '上饭', 'expressions': ['蛋包饭']}]},
        {'id': 'symbol', 'options': [{'label': '问号', 'expressions': ['问号']}]},
        {'id': 'rhand', 'options': [{'label': '挤番茄酱', 'motion': 'Ketchup', 'requires': ['蛋包饭']}]},
        {'id': 'selfie', 'options': [{'label': '自拍', 'motion': 'Selfie', 'requires': ['掏出手机']}]},
    ]}}
    (directory / 'pet.json').write_text(json.dumps(manifest))
    return directory, profile


def test_whale_catalog_exposes_every_motion_without_changing_source(whale_assets):
    directory, original = whale_assets
    profile = whale_profile()
    motions = profile['LocalControls']['motions']
    assert len(motions) == 4
    assert [(motion['group'], motion['index']) for motion in motions] == [
        ('Idle', 0), ('Ketchup', 0), ('Selfie', 0), ('Selfie', 1)]
    assert motions[1]['name'] == '挤番茄酱'
    assert motions[1]['requires'] == ['蛋包饭']
    assert motions[2]['requires'] == ['掏出手机']
    assert motions[1]['parameters'] == ['hand']
    assert profile['LocalControls']['expressions'][0]['slot'] == 'lhand'
    assert profile['LocalControls']['expressions'][1]['slot'] == 'symbol'
    assert profile['LocalControls']['aliases']['上饭'] == '蛋包饭'
    expression = profile['LocalControls']['expressions'][0]
    assert expression['values'] == [{'Id': 'rice', 'Value': 1, 'Blend': 'Overwrite'}]
    assert expression['fadeIn'] == .4
    assert expression['fadeOut'] == .1
    assert 'PrivateNote' not in expression
    assert json.loads((directory / 'DSWhale.model3.json').read_text()) == original


def test_whale_catalog_rejects_motion_path_outside_model(whale_assets, tmp_path):
    directory, _ = whale_assets
    private = tmp_path / 'private.motion3.json'
    private.write_text('{"Curves":[]}')
    (directory / 'idle.motion3.json').unlink()
    (directory / 'idle.motion3.json').symlink_to(private)
    with pytest.raises(ValueError, match='outside'):
        whale_profile()


@pytest.mark.parametrize('requirements', [[], ['问号']])
def test_whale_white_claw_layer_retains_its_base_and_declared_requirements(whale_assets, requirements):
    directory, source = whale_assets
    # Same multi-expression option as the supplied pet.json: white recolors the pink base.
    manifest = json.loads((directory / 'pet.json').read_text())
    white = {'label': '白魔爪', 'expressions': ['桌面粉魔爪', '魔爪换色']}
    if requirements:
        white['requires'] = requirements
    manifest['live2d']['expressionSlots'].append({'id': 'claw', 'options': [
        {'label': '粉魔爪', 'expressions': ['桌面粉魔爪']}, white]})
    (directory / 'pet.json').write_text(json.dumps(manifest))
    for name, parameter in [('桌面粉魔爪', 'claw'), ('魔爪换色', 'claw_color')]:
        filename = f'{parameter}.exp3.json'
        source['FileReferences']['Expressions'].append({'Name': name, 'File': filename})
        (directory / filename).write_text(json.dumps({'Parameters': [
            {'Id': parameter, 'Value': 1, 'Blend': 'Overwrite'}]}))
    (directory / 'DSWhale.model3.json').write_text(json.dumps(source))
    catalog = {entry['name']: entry for entry in whale_profile()['LocalControls']['expressions']}
    assert catalog['桌面粉魔爪']['slot'] == catalog['魔爪换色']['slot'] == 'claw'
    assert not catalog['桌面粉魔爪'].get('layer', False)
    assert catalog['魔爪换色']['layer'] is True
    assert catalog['魔爪换色']['requires'] == [*requirements, '桌面粉魔爪']
    assert json.loads((directory / 'pet.json').read_text()) == manifest
