"""Synthetic visible rows only; never launches Companion or native input."""
from copy import deepcopy

import pytest

from tools.companion_events.visible_reader import VisibleReader


def snapshot(*rows, live='live', identity='a' * 64):
    return {'schema': 1, 'source': 'companion_visible_ui', 'identity': identity,
            'live_state': live, 'panels': {'comments': [1, 2, 300, 400]}, 'rows': list(rows)}


def row(key='-1', **patch):
    return {'row_id': 'ia2:' + key, 'kind': 'comment', 'nickname': '观众',
            'text': '晚上好', 'quantity': None, 'self': False, 'value_diamonds': None, **patch}


def test_empty_public_panel_is_attached_without_an_event():
    reader = VisibleReader()
    result = reader.observe(snapshot(live='offline'))
    assert result['connection'] == 'attached' and result['events'] == []


def test_first_frame_and_reenable_establish_baselines_not_history_events():
    reader = VisibleReader()
    assert not reader.observe(snapshot(row()))['events']
    result = reader.observe(snapshot(row(), row('-2')))
    assert len(result['events']) == 1
    event = result['events'][0]
    assert event['source'] == 'companion_visible_ui' and event['value_diamonds'] is None
    assert event['local_id'].startswith('visible:') and 'platform_message_id' not in event
    assert not reader.observe(snapshot(row(), row('-2')))['events']
    assert reader.observe(snapshot(row()), enabled=False)['connection'] == 'disconnected'
    assert not reader.observe(snapshot(row(), row('-2'), row('-3')))['events']


def test_offline_unknown_identity_or_live_transition_never_replays_old_rows():
    reader = VisibleReader()
    for view in (snapshot(row(), live='offline'), snapshot(row('-2'), live='unknown'),
                 snapshot(row('-3')), snapshot(row('-4'), identity='b' * 64)):
        assert not reader.observe(view)['events']
    assert reader.observe(snapshot(row('-4'), row('-5'), identity='b' * 64))['events']


@pytest.mark.parametrize('patch', [
    {'source': 'qq'}, {'identity': 'not-a-hash'}, {'live_state': True}, {'panels': {}},
    {'rows': [row(kind='private')]}, {'rows': [row(row_id='platform:1')]},
    {'rows': [row(value_diamonds=True)]}, {'rows': [row(account='private')]},
    {'rows': [row(quantity=True)]}, {'rows': [row(quantity=0)]}, {'rows': [row(self=1)]},
    {'rows': [row(gift_identity='a'*64)]},
    {'rows': [row(kind='gift',gift_identity='not-a-digest')]},
    {'rows': [row(text='x' * 4097)]}, {'rows': [row(), row()]},
])
def test_invalid_or_unproven_input_is_rejected_and_drops_old_baseline(patch):
    reader = VisibleReader()
    reader.observe(snapshot())
    bad = deepcopy(snapshot(row()))
    bad.update(patch)
    with pytest.raises(ValueError):
        reader.observe(bad)
    assert not reader.observe(snapshot(row()))['events']


def test_only_explicit_ui_quantity_and_value_are_preserved_without_inference():
    reader = VisibleReader()
    view = snapshot()
    view['panels']['gifts'] = [1, 2, 300, 400]
    reader.observe(view)
    view['rows'] = [row('-2', kind='gift', quantity=None),
                    row('-3', kind='gift', quantity=2, value_diamonds=3),
                    row('-4', kind='entrance', self=True)]
    events = reader.observe(view)['events']
    assert events[0]['quantity'] is None and events[0]['value_diamonds'] is None
    assert events[1]['quantity'] == 2 and events[1]['value_diamonds'] == 3
    assert events[2]['kind'] == 'entrance' and events[2]['self'] is True


def test_unknown_self_stays_unknown_instead_of_claiming_audience_identity():
    reader = VisibleReader()
    reader.observe(snapshot())
    event = reader.observe(snapshot(row(self=None)))['events'][0]
    assert event['self'] is None


def test_recycled_row_updates_have_distinct_local_ids_but_redraws_do_not_repeat():
    reader = VisibleReader()
    view = snapshot()
    view['panels']['gifts'] = [1, 2, 300, 400]
    reader.observe(view)
    view['rows'] = [row(kind='gift', quantity=2)]
    first = reader.observe(view)['events'][0]
    assert not reader.observe(deepcopy(view))['events']
    view['rows'][0]['quantity'] = 5
    updated = reader.observe(view)['events'][0]
    assert updated['row_id'] == first['row_id'] and updated['local_id'] != first['local_id']
    assert not reader.observe(deepcopy(view))['events']
    view['rows'][0]['text'] = '又来啦'
    text_update = reader.observe(view)['events'][0]
    assert text_update['local_id'] != updated['local_id']
    view['rows'][0]['text'] = '晚上好'
    returned = reader.observe(view)['events'][0]
    assert returned['local_id'] not in (first['local_id'], updated['local_id'], text_update['local_id'])
    assert not reader.observe(view)['events']


def test_optional_identity_metadata_does_not_replay_a_row_or_guess_its_sender():
    reader=VisibleReader()
    reader.observe(snapshot(row()))
    assert not reader.observe(snapshot(row(viewer_key='a'*64)))['events']
    assert not reader.observe(snapshot(row()))['events']
    # A new body without metadata must remain anonymous, despite a previously
    # proven sender on this UI object. The key is retained only for dedup.
    changed=reader.observe(snapshot(row(text='我今天加班很累')))['events'][0]
    assert 'viewer_key' not in changed
    assert not reader.observe(snapshot(row(text='我今天加班很累',viewer_key='a'*64)))['events']


def test_two_proven_accounts_with_equal_names_and_text_are_not_merged():
    reader=VisibleReader()
    reader.observe(snapshot())
    first=reader.observe(snapshot(row(viewer_key='a'*64)))['events'][0]
    assert not reader.observe(snapshot(row()))['events']
    second=reader.observe(snapshot(row(viewer_key='b'*64)))['events'][0]
    assert first['local_id']!=second['local_id']
    assert first['viewer_key']=='a'*64 and second['viewer_key']=='b'*64


@pytest.mark.parametrize('key',[None,True,'',123,'A'*64,'a'*63,'a'*65,'123456789'])
def test_viewer_key_has_only_the_privileged_hash_shape(key):
    with pytest.raises(ValueError):
        VisibleReader().observe(snapshot(row(viewer_key=key)))


def test_generic_notices_cannot_assign_a_viewer_identity():
    with pytest.raises(ValueError):
        VisibleReader().observe(snapshot(row(kind='notice',viewer_key='a'*64)))
