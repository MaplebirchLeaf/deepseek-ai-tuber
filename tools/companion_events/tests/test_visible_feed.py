"""UI observations use the existing feed port, never platform HTTP or fake IDs."""
from copy import deepcopy
import pytest
from tools.companion_events.visible_feed import VisibleFeed
from capabilities.broadcast_adapter import validate


def snapshot(*rows, live='live', identity='a'*64):
    return dict(schema=1, source='companion_visible_ui', identity=identity,
                live_state=live, panels={'comments':[1,2,200,300], 'gifts':[1,2,200,100]}, rows=list(rows))


def row(identifier='ia2:-1', *, kind='comment', text='鲸鱼你好', quantity=None, price=None, own=None):
    return dict(row_id=identifier, kind=kind, nickname='观众甲', text=text,
                quantity=quantity, self=own, value_diamonds=price)


def feed():
    return VisibleFeed(snapshotter=lambda: pytest.fail('no native calls in pure tests'), clock=lambda:1000, background=False)


def test_first_snapshot_seeds_history_then_new_public_row_uses_poll_ack_contract():
    f=feed();f.accept(snapshot(row()))
    assert validate(f.poll())['events']==[]
    f.accept(snapshot(row(),row('ia2:-2')))
    batch=validate(f.poll());assert len(batch['events'])==1
    event=batch['events'][0]
    assert event['event_id'].startswith('visible:') and event['username']=='观众甲'
    assert event['text']=='鲸鱼你好' and 'viewer_key' not in event
    assert f.poll()==batch
    assert f.ack('not-the-batch')=={'acknowledged':False}
    assert f.ack(batch['batch_id'])=={'acknowledged':True}
    assert f.poll()['events']==[]
    f.close()


def test_proven_identity_reaches_all_typed_events_and_song_request_without_raw_id():
    f=feed();f.accept(snapshot())
    rows=[row('ia2:-1',text='点歌 let me go'),row('ia2:-2',kind='gift',text='小心心',quantity=1,price=1),
          row('ia2:-3',kind='entrance',text='来了')]
    for item in rows:item['viewer_key']='b'*64
    f.accept(snapshot(*rows));batch=validate(f.poll())
    assert [e['kind'] for e in batch['events']]==['comment','gift','entrance']
    assert all(e['viewer_key']=='b'*64 for e in batch['events'])
    assert all('viewer_uid' not in e for e in batch['events'])
    assert f.poll()==batch
    assert f.ack(batch['batch_id'])=={'acknowledged':True}


def test_identity_enrichment_and_dropout_cannot_recredit_gifts():
    f=feed();f.accept(snapshot())
    gift=row(kind='gift',text='小心心',quantity=1,price=1)
    f.accept(snapshot(gift));first=f.poll();f.ack(first['batch_id'])
    gift['viewer_key']='a'*64
    f.accept(snapshot(gift));assert not f.poll()['events']
    del gift['viewer_key']
    f.accept(snapshot(gift));assert not f.poll()['events']
    gift['quantity']=2
    f.accept(snapshot(gift));second=f.poll()
    assert second['events'][0]['quantity']==2
    assert 'viewer_key' not in second['events'][0]
    assert second['events'][0]['combo_key']==first['events'][0]['combo_key']
    f.ack(second['batch_id'])
    gift['viewer_key']='a'*64
    f.accept(snapshot(gift));assert not f.poll()['events']


def test_different_proven_gift_senders_with_same_nickname_get_different_combos():
    f=feed();f.accept(snapshot())
    gift=row(kind='gift',text='小心心',quantity=1,price=1)
    gift['viewer_key']='a'*64
    f.accept(snapshot(gift));first=f.poll();f.ack(first['batch_id'])
    gift['viewer_key']='b'*64
    f.accept(snapshot(gift));second=f.poll()
    assert second['events'][0]['combo_key']!=first['events'][0]['combo_key']
    assert second['events'][0]['quantity']==1
    assert second['events'][0]['viewer_key']=='b'*64


def test_silent_identity_enrichment_preserves_new_sender_combo_boundary():
    f=feed();f.accept(snapshot())
    gift=row(kind='gift',text='小心心',quantity=1,price=1)
    f.accept(snapshot(gift));first=f.poll();f.ack(first['batch_id'])
    gift['viewer_key']='a'*64
    f.accept(snapshot(gift));assert not f.poll()['events']
    gift['viewer_key']='b'*64
    f.accept(snapshot(gift));second=f.poll()
    assert second['events'][0]['quantity']==1
    assert second['events'][0]['combo_key']!=first['events'][0]['combo_key']


@pytest.mark.parametrize('gap_quantity',[None,2])
def test_silent_identity_enrichment_after_an_anonymous_revision_cannot_merge_proven_senders(gap_quantity):
    f=feed();f.accept(snapshot())
    gift=row(kind='gift',text='小心心',quantity=1,price=1);gift['viewer_key']='a'*64
    f.accept(snapshot(gift));first=f.poll();old_combo=first['events'][0]['combo_key'];f.ack(first['batch_id'])
    gap={key:value for key,value in gift.items() if key!='viewer_key'};gap['quantity']=gap_quantity
    f.accept(snapshot(gap));pending=f.poll()
    if pending['events']:
        assert all('viewer_key' not in event for event in pending['events'])
        f.ack(pending['batch_id'])
    gap['viewer_key']='b'*64;f.accept(snapshot(gap))
    assert f.poll()['events']==[]  # Current metadata cannot attach itself to the old anonymous fact.
    if gap_quantity is None:
        gap['quantity']=1;f.accept(snapshot(gap));assert f.poll()['events']==[]
    gap['quantity']=3 if gap_quantity==2 else 2
    f.accept(snapshot(gap));event=f.poll()['events'][0]
    assert event['quantity']==1 and event['combo_key']!=old_combo and event['viewer_key']=='b'*64


def test_unknown_units_are_not_credited_even_when_sender_identity_changes():
    f=feed();f.accept(snapshot())
    gift=row(kind='gift',text='小心心',quantity=None,price=1)
    gift['viewer_key']='a'*64
    f.accept(snapshot(gift));first=f.poll();f.ack(first['batch_id'])
    gift.update(quantity=4,viewer_key='b'*64)
    f.accept(snapshot(gift));assert not f.poll()['events']
    gift['quantity']=5
    f.accept(snapshot(gift));event=f.poll()['events'][0]
    assert event['quantity']==1 and event['viewer_key']=='b'*64


def test_offline_unknown_self_and_identity_boundaries_never_import_history():
    f=feed();f.accept(snapshot(live='offline'))
    assert f.poll()['connection']=='waiting_live'
    f.accept(snapshot(row(),live='live'));assert not f.poll()['events']
    f.accept(snapshot(row(),row('ia2:-2',own=True)));assert not f.poll()['events']
    f.accept(snapshot(row('ia2:-3'),identity='b'*64));assert not f.poll()['events']
    f.accept(snapshot(row('ia2:-4'),identity='b'*64,live='unknown'))
    assert f.poll()['connection']=='attached' and not f.poll()['events']
    f.close();assert f.poll()['connection']=='disconnected'


def test_gift_versions_keep_local_combo_and_only_confirmed_unit_price():
    f=feed();f.accept(snapshot())
    f.accept(snapshot(row(kind='gift',text='小心心',quantity=2,price=1)))
    first=validate(f.poll());one=first['events'][0]
    assert one['kind']=='gift' and one['quantity']==2 and one['gift_unit_price']==1
    assert len(one['combo_key'])==64
    f.ack(first['batch_id'])
    f.accept(snapshot(row(kind='gift',text='小心心',quantity=5,price=1)))
    two=validate(f.poll())['events'][0]
    assert two['quantity']==5 and two['combo_key']==one['combo_key']
    assert two['event_id']!=one['event_id']


def test_unknown_gift_quantity_is_only_a_thank_you_notice_without_gift_accounting():
    f=feed();f.accept(snapshot())
    f.accept(snapshot(row(kind='gift',text='玫瑰',quantity=None,price=99)))
    event=validate(f.poll())['events'][0]
    assert event['kind']=='comment' and '数量未确认' in event['text']
    assert 'gift_unit_price' not in event and 'combo_key' not in event
    first=f.poll();f.ack(first['batch_id'])
    f.accept(snapshot(row(kind='gift',text='玫瑰',quantity=3,price=99)))
    assert f.poll()['events']==[]  # First known count is a baseline, not three new gifts.


@pytest.mark.parametrize('initial_quantity',[None,1])
def test_same_gift_body_metadata_loss_cannot_repeat_a_thank_you(initial_quantity):
    f=feed();f.accept(snapshot())
    gift=row(kind='gift',text='送出 小心心 x1',quantity=initial_quantity,price=1)
    if initial_quantity is not None:gift['gift_identity']='a'*64
    f.accept(snapshot(gift));first=f.poll();f.ack(first['batch_id'])
    changed={**gift,'quantity':None,'value_diamonds':None};changed.pop('gift_identity',None)
    f.accept(snapshot(changed))
    assert f.poll()['events']==[]


def test_unchanged_known_count_keeps_its_latest_body_for_metadata_loss_dedup():
    f=feed();f.accept(snapshot())
    gift=row(kind='gift',text='小心心 x1',quantity=1,price=1);gift['gift_identity']='a'*64
    f.accept(snapshot(gift));first=f.poll();f.ack(first['batch_id'])
    gift['text']+=' synthetic decoration';f.accept(snapshot(gift));assert f.poll()['events']==[]
    missing={**gift,'quantity':None};missing.pop('gift_identity')
    f.accept(snapshot(missing));assert f.poll()['events']==[]


@pytest.mark.parametrize('boundary',['viewer','gift'])
def test_unknown_gift_from_a_proven_new_sender_or_gift_gets_its_own_baseline(boundary):
    f=feed();f.accept(snapshot())
    gift=row(kind='gift',text='小心心',quantity=5,price=1)
    gift['viewer_key']='a'*64
    f.accept(snapshot(gift));first=f.poll();old_combo=first['events'][0]['combo_key'];f.ack(first['batch_id'])
    changed={**gift,'quantity':None}
    if boundary=='viewer':changed['viewer_key']='b'*64
    else:changed['text']='玫瑰'
    f.accept(snapshot(changed));unknown=f.poll()
    assert len(unknown['events'])==1 and unknown['events'][0]['kind']=='comment'
    f.ack(unknown['batch_id'])
    changed['quantity']=1;f.accept(snapshot(changed))
    assert f.poll()['events']==[]  # Do not backfill units from the unknown phase.
    changed['quantity']=2;f.accept(snapshot(changed));new=f.poll()['events'][0]
    assert new['kind']=='gift' and new['quantity']==1 and new['combo_key']!=old_combo
    assert new['viewer_key']==changed['viewer_key']


def test_same_proven_viewer_renaming_during_metadata_loss_does_not_restart_a_combo():
    f=feed();f.accept(snapshot())
    gift=row(kind='gift',text='小心心',quantity=1,price=1);gift['viewer_key']='a'*64
    f.accept(snapshot(gift));first=f.poll();combo=first['events'][0]['combo_key'];f.ack(first['batch_id'])
    renamed={**gift,'nickname':'更新后的展示名','quantity':None}
    f.accept(snapshot(renamed));assert f.poll()['events']==[]
    renamed['quantity']=2;f.accept(snapshot(renamed));new=f.poll()['events'][0]
    assert new['combo_key']==combo and new['quantity']==2 and new['viewer_key']=='a'*64


@pytest.mark.parametrize('gap',[False,True])
def test_complete_system_gift_sender_rename_keeps_proven_viewer_combo(monkeypatch,gap):
    from tools.companion_events import visible_native as native,gift_catalog
    prices=[{'小心心':1}]
    monkeypatch.setattr(gift_catalog,'load_prices',lambda _:prices[0])
    config={'prefix':'/private/prefix','gift_catalog':'/private/prefix/drive_c/users/fixture/AppData/Roaming/webcast_mate/WBStore/giftStore.json'}
    def version(name,count):
        item=row(kind='gift',text=f'{name} 送出 小心心 x{count}')
        item.update(nickname=name,viewer_key='a'*64)
        value=snapshot(item);native.gift_values(value,config)
        return value
    f=feed();f.accept(snapshot());f.accept(version('旧昵称',1))
    first=f.poll();combo=first['events'][0]['combo_key'];f.ack(first['batch_id'])
    if gap:
        prices[0]={};f.accept(version('新昵称',2));unknown=f.poll()
        assert len(unknown['events'])==1 and unknown['events'][0]['kind']=='comment'
        f.ack(unknown['batch_id']);prices[0]={'小心心':1}
    f.accept(version('新昵称',2));event=f.poll()['events'][0]
    assert event['kind']=='gift' and event['quantity']==2 and event['combo_key']==combo
    assert event['viewer_key']=='a'*64


@pytest.mark.parametrize('changed',['viewer','gift','anonymous_name'])
def test_complete_gift_templates_keep_distinct_sender_and_gift_boundaries(monkeypatch,changed):
    from tools.companion_events import visible_native as native,gift_catalog
    monkeypatch.setattr(gift_catalog,'load_prices',lambda _:{'小心心':1,'玫瑰':2})
    config={'prefix':'/private/prefix','gift_catalog':'/private/prefix/drive_c/users/fixture/AppData/Roaming/webcast_mate/WBStore/giftStore.json'}
    def version(name,gift,key):
        item=row(kind='gift',text=f'{name} 送出 {gift} x1');item['nickname']=name
        if key:item['viewer_key']=key*64
        value=snapshot(item);native.gift_values(value,config);return value
    f=feed();f.accept(snapshot())
    f.accept(version('旧昵称','小心心',None if changed=='anonymous_name' else 'a'))
    first=f.poll();combo=first['events'][0]['combo_key'];f.ack(first['batch_id'])
    f.accept(version('新昵称' if changed=='anonymous_name' else '旧昵称',
        '玫瑰' if changed=='gift' else '小心心',
        None if changed=='anonymous_name' else 'b' if changed=='viewer' else 'a'))
    event=f.poll()['events'][0]
    assert event['combo_key']!=combo and event['quantity']==1


def test_known_counter_survives_a_catalogue_and_count_span_gap_without_losing_its_increment(monkeypatch):
    from tools.companion_events import visible_native as native,gift_catalog
    prices=[{'小心心':1}]
    monkeypatch.setattr(gift_catalog,'load_prices',lambda _:prices[0])
    config={'prefix':'/private/prefix','gift_catalog':'/private/prefix/drive_c/users/fixture/AppData/Roaming/webcast_mate/WBStore/giftStore.json'}
    def version(count,typed):
        item=row(kind='gift',text=f'送出 小心心 x{count}')
        value=snapshot(item);spans=[{'kind':'name','text':'小心心'}]
        if typed:spans.append({'kind':'count','text':f'x{count}'})
        native.gift_values(value,config,{item['row_id']:spans})
        return value
    f=feed();f.accept(snapshot());f.accept(version(1,True))
    first=f.poll();combo=first['events'][0]['combo_key'];f.ack(first['batch_id'])
    prices[0]={};f.accept(version(2,False));unknown=f.poll()
    assert unknown['events'][0]['kind']=='comment' and 'combo_key' not in unknown['events'][0]
    f.ack(unknown['batch_id']);prices[0]={'小心心':1}
    f.accept(version(2,True));confirmed=f.poll()['events']
    assert len(confirmed)==1 and confirmed[0]['quantity']==2 and confirmed[0]['combo_key']==combo


def test_unknown_count_cannot_be_recredited_when_structural_identity_becomes_available():
    f=feed();f.accept(snapshot())
    f.accept(snapshot(row(kind='gift',text='小心心',quantity=None,price=1)))
    first=f.poll();f.ack(first['batch_id'])
    known=row(kind='gift',text='小心心 x3',quantity=3,price=1)
    known['gift_identity']='d'*64
    f.accept(snapshot(known));assert not f.poll()['events']
    known.update(quantity=4,text='小心心 x4')
    f.accept(snapshot(known));assert f.poll()['events'][0]['quantity']==1


def test_complete_public_notice_can_prompt_a_reply_without_inventing_entrance_facts():
    f=feed();f.accept(snapshot())
    visible=row(kind='notice',text='观众乙 进入直播间');visible['nickname']=''
    f.accept(snapshot(visible))
    batch=validate(f.poll());event=batch['events'][0]
    assert event['kind']=='comment' and event['username']=='直播间提示'
    assert event['text']=='公开互动提示：观众乙 进入直播间'
    assert event['quantity']==1 and 'gift_unit_price' not in event and 'combo_key' not in event
    f.ack(batch['batch_id']);f.accept(snapshot(visible))
    assert f.poll()['events']==[]


def test_public_notice_with_prefix_over_limit_is_dropped_whole():
    f=feed();f.accept(snapshot())
    f.accept(snapshot(row(kind='notice',text='字'*4000)))
    assert f.poll()['events']==[] and f.poll()['degraded'] is True


def test_existing_gift_counter_baseline_is_never_recredited_after_an_explicit_offline_boundary():
    f=feed();f.accept(snapshot(row(kind='gift',quantity=5,price=1)))
    f.accept(snapshot(row(kind='gift',quantity=6,price=1)))
    one=f.poll();assert one['events'][0]['quantity']==1
    f.ack(one['batch_id'])
    f.accept(snapshot(row(kind='gift',quantity=10,price=1),live='offline'))
    f.accept(snapshot(row(kind='gift',quantity=10,price=1)))
    assert not f.poll()['events']
    f.accept(snapshot(row(kind='gift',quantity=11,price=1)))
    assert f.poll()['events'][0]['quantity']==1


def test_same_public_identity_unknown_suspends_without_ack_loss_or_renewing_live():
    f=feed();now=[1000];f.clock=lambda:now[0]
    f.accept(snapshot(row(kind='gift',quantity=5,price=1)))
    f.accept(snapshot(row(kind='gift',quantity=6,price=1)))
    pending=f.poll();assert pending['events'][0]['quantity']==1
    song=row('ia2:-2',text='点歌 let me go')
    now[0]=1001
    f.accept(snapshot(row(kind='gift',quantity=8,price=1),song,live='unknown'))
    held=f.poll()
    assert held['connection']=='attached' and held['events']==[]
    assert held['heartbeat_at']==pending['heartbeat_at']  # Unknown is not new Live proof.
    now[0]=1002
    f.accept(snapshot(row(kind='gift',quantity=8,price=1),song))
    resumed=f.poll();assert resumed['batch_id']==pending['batch_id'] and resumed['events']==pending['events']
    assert f.ack(pending['batch_id'])=={'acknowledged':True}
    next_batch=f.poll();events=next_batch['events']
    assert [(e['kind'],e['quantity']) for e in events]==[('gift',3),('comment',1)]
    assert events[0]['combo_key']==pending['events'][0]['combo_key']
    assert events[1]['text']=='点歌 let me go'
    f.ack(next_batch['batch_id'])
    f.accept(snapshot(row(kind='gift',quantity=8,price=1),song))
    assert not f.poll()['events']


def test_unknown_hold_is_bounded_and_new_identity_never_replays_the_old_batch():
    for replacement in ('expire','recover_after_deadline','new_identity'):
        f=feed();now=[1000];f.clock=lambda:now[0]
        f.accept(snapshot());f.accept(snapshot(row()))
        old=f.poll()
        f.accept(snapshot(row(),live='unknown'))
        if replacement=='expire':
            now[0]=1046;f.accept(snapshot(row(),live='unknown'))
            f.accept(snapshot(row()))
        elif replacement=='recover_after_deadline':
            now[0]=1046;f.accept(snapshot(row()))
        else:
            f.accept(snapshot(row(),live='unknown',identity='b'*64))
            f.accept(snapshot(row(),identity='b'*64))
        assert not f.poll()['events']
        assert f.ack(old['batch_id'])=={'acknowledged':False}


def test_reader_failure_diagnostics_use_fixed_codes_without_exception_content():
    import subprocess
    assert VisibleFeed._read_error(ValueError('desktop_locked_or_unknown'))=='desktop_locked_or_unknown'
    assert VisibleFeed._read_error(subprocess.TimeoutExpired('PRIVATE_CANARY',1))=='native_timeout'
    assert VisibleFeed._read_error(ValueError('PRIVATE_CANARY token=do-not-log'))=='read_rejected'


def test_authenticated_native_timeout_holds_pending_until_same_identity_recovers():
    from tools.companion_events.visible_native import ReadTemporarilyUnavailable
    f=feed();now=[1000];f.clock=lambda:now[0]
    f.accept(snapshot());f.accept(snapshot(row()))
    pending=f.poll();now[0]=1001
    f._failed_read(ReadTemporarilyUnavailable('native_timeout','a'*64))
    assert f.poll()['connection']=='disconnected' and not f.poll()['events']
    assert f.poll()['heartbeat_at']==1000
    now[0]=1002
    f.accept(snapshot(row(),row('ia2:-2',text='点歌 let me go')))
    assert f.poll()['events']==pending['events']
    f.ack(pending['batch_id']);new=f.poll()
    assert [event['text'] for event in new['events']]==['点歌 let me go']
    f.ack(new['batch_id'])
    f.accept(snapshot(row(),row('ia2:-2',text='点歌 let me go')))
    assert not f.poll()['events']


def test_transient_read_hold_rejects_raw_timeout_lock_new_identity_and_expiry():
    import subprocess
    from tools.companion_events.visible_native import ReadTemporarilyUnavailable
    failures=[subprocess.TimeoutExpired('fixed-helper',8),ValueError('desktop_locked_or_unknown'),
              ValueError('configuration_or_process_changed'),ValueError('target_or_helper_changed'),
              ValueError('invalid_native_row'),ReadTemporarilyUnavailable('native_timeout','b'*64)]
    for error in failures:
        f=feed();f.accept(snapshot());f.accept(snapshot(row()));old=f.poll()
        f._failed_read(error)
        f.accept(snapshot(row()))
        assert not f.poll()['events']
        assert f.ack(old['batch_id'])=={'acknowledged':False}
    for recovery in ('expired','new_identity','offline'):
        f=feed();now=[1000];f.clock=lambda:now[0]
        f.accept(snapshot());f.accept(snapshot(row()));old=f.poll()
        f._failed_read(ReadTemporarilyUnavailable('public_panel_temporarily_missing','a'*64))
        if recovery=='expired':
            now[0]=1046;f.accept(snapshot(row()))
        elif recovery=='new_identity':
            f.accept(snapshot(row(),identity='b'*64))
        else:
            f.accept(snapshot(row(),live='offline'));f.accept(snapshot(row()))
        assert not f.poll()['events']
        assert f.ack(old['batch_id'])=={'acknowledged':False}


def test_gift_counter_reset_gets_a_new_local_combo_instead_of_losing_new_gifts():
    f=feed();f.accept(snapshot())
    f.accept(snapshot(row(kind='gift',quantity=5)))
    one=f.poll();f.ack(one['batch_id'])
    f.accept(snapshot(row(kind='gift',quantity=2)))
    two=f.poll()['events'][0]
    assert two['quantity']==2 and two['combo_key']!=one['events'][0]['combo_key']


def test_recycled_gift_row_does_not_merge_different_sender_or_gift():
    f=feed();f.accept(snapshot())
    f.accept(snapshot(row(kind='gift',quantity=5,text='小心心')))
    one=f.poll();f.ack(one['batch_id'])
    changed=row(kind='gift',quantity=7,text='玫瑰');changed['nickname']='观众乙'
    f.accept(snapshot(changed));two=f.poll()['events'][0]
    assert two['quantity']==7 and two['combo_key']!=one['events'][0]['combo_key']


def test_real_rtf_count_text_updates_keep_combo_and_full_guarded_body(monkeypatch):
    from tools.companion_events import visible_native as native, gift_catalog
    monkeypatch.setattr(gift_catalog,'load_prices',lambda _:{'小心心':1,'玫瑰':1})
    config={'prefix':'/private/prefix','gift_catalog':'/private/prefix/drive_c/users/viewer/AppData/Roaming/webcast_mate/WBStore/giftStore.json'}
    def gift(quantity, name='小心心', suffix=''):
        item=row(kind='gift',text=f'送出 {name} x{quantity}'+suffix)
        view=snapshot(item)
        native.gift_values(view,config,{item['row_id']:[{'kind':'name','text':name},{'kind':'name','text':f'x{quantity}'}]})
        return view
    f=feed();f.accept(snapshot())
    f.accept(gift(1));first=validate(f.poll());f.ack(first['batch_id'])
    f.accept(gift(2,suffix=' PRIVATE_CANARY'));second=validate(f.poll());f.ack(second['batch_id'])
    assert second['events'][0]['combo_key']==first['events'][0]['combo_key']
    assert second['events'][0]['quantity']==2
    assert second['events'][0]['text']=='送出 小心心 x2 PRIVATE_CANARY'
    assert 'gift_identity' not in second['events'][0]
    f.accept(gift(2,name='玫瑰'));third=validate(f.poll())
    assert third['events'][0]['combo_key']!=second['events'][0]['combo_key']
    assert third['events'][0]['quantity']==2


def test_typed_public_entrance_reaches_existing_worker_contract_without_promoting_chat():
    f=feed();f.accept(snapshot())
    f.accept(snapshot(row(kind='entrance',text='来了')))
    first=validate(f.poll());event=first['events'][0]
    assert (event['kind'],event['username'],event['quantity'])==('entrance','观众甲',1)
    f.ack(first['batch_id'])
    f.accept(snapshot(row('ia2:-2',kind='comment',text='来了')))
    assert validate(f.poll())['events'][0]['kind']=='comment'


def test_invalid_snapshot_clears_visibility_and_freshness_expires():
    f=feed();f.accept(snapshot())
    broken=snapshot();broken['panels']={}
    with pytest.raises(ValueError):f.accept(broken)
    assert f.poll()['connection']=='disconnected'


def test_reader_failure_drops_pending_rows_and_rebaselines_same_identity():
    f=feed();f.accept(snapshot(row(kind='gift',quantity=5)))
    f.accept(snapshot(row(kind='gift',quantity=6)))
    old=f.poll();assert old['events'][0]['quantity']==1
    broken=snapshot();broken['panels']={}
    with pytest.raises(ValueError):f.accept(broken)
    assert f.ack(old['batch_id'])=={'acknowledged':False}
    f.accept(snapshot(row(kind='gift',quantity=10)))
    assert f.poll()['events']==[]
    f.accept(snapshot(row(kind='gift',quantity=11)))
    assert f.poll()['events'][0]['quantity']==1


def test_native_watch_never_blocks_poll_and_close_cancels_only_its_reader():
    import threading,time
    entered,release=threading.Event(),threading.Event()
    class Source:
        def __call__(self):
            entered.set();assert release.wait(1);return snapshot(row())
        def close(self):release.set()
    f=VisibleFeed(Source())
    start=time.monotonic()
    assert f.poll()['connection']=='disconnected'
    assert time.monotonic()-start<.2 and entered.wait(1)
    f.close();assert f.poll()['events']==[] and not f._thread.is_alive()
    f.accept(snapshot());f.clock=lambda:1006
    assert f.poll()['connection']=='disconnected'


def test_watch_logs_only_fixed_snapshot_diagnostics_not_public_text(caplog,capsys,monkeypatch):
    from tools.companion_events import visible_feed as module
    private='ROW_AND_ACCOUNT_MUST_NOT_BE_LOGGED'
    value=snapshot(row(text=private),live='unknown')
    value['rows'][0]['nickname']=private
    value['diagnostic']={'deadline_exhausted':True,'phase':'/private/'+private,'nodes':53,
        'discovery_nodes':47,'public_nodes':6,'public_cuts':2,'cache_hits':0,
        'control_cache_hit':0,'unexpected':private}
    f=VisibleFeed(lambda:value,clock=lambda:1000,background=False)
    times=iter([100.,104.,104.]);monkeypatch.setattr(module.time,'monotonic',lambda:next(times))
    monkeypatch.setattr(f._stop,'wait',lambda _timeout:f._stop.set())
    with caplog.at_level('WARNING',logger=module.__name__):f._watch()
    messages=[r.getMessage() for r in caplog.records if ' snapshot ' in r.getMessage()]
    assert len(messages)==1
    assert 'state=unknown elapsed_ms=4000 deadline=1 phase=unknown nodes=53' in messages[0]
    assert 'discovery_nodes=47 public_nodes=6' in messages[0] and 'public_cuts=2' in messages[0]
    assert private not in caplog.text and '/private/' not in caplog.text
    assert capsys.readouterr().out==''


@pytest.mark.parametrize('state,elapsed,expected',[
    ('live',.4,1.),('live',3.5,.5),('live',4.,.05),('live',7.,.05),
    ('offline',4.,1.),('unknown',4.,1.),
])
def test_slow_live_reads_do_not_add_a_full_second_of_idle_but_keep_other_backoff(monkeypatch,state,elapsed,expected):
    from tools.companion_events import visible_feed as module
    now=[100.]
    def observe():
        now[0]+=elapsed
        return snapshot(live=state)
    f=VisibleFeed(observe,clock=lambda:now[0],background=False)
    monkeypatch.setattr(module.time,'monotonic',lambda:now[0])
    waits=[]
    def wait(delay):
        waits.append(delay);f._stop.set()
    monkeypatch.setattr(f._stop,'wait',wait)
    f._watch()
    assert waits==pytest.approx([expected])
    # Only a completed observation advanced the heartbeat, never the wait.
    assert f._heartbeat==int(100.+elapsed)


def test_slow_read_scheduling_does_not_extend_freshness_or_change_ack_and_complete_rows():
    now=[100.];f=VisibleFeed(lambda:None,clock=lambda:now[0],background=False)
    f.accept(snapshot())
    body='点歌 let me go '+('完整正文'*100)
    f.accept(snapshot(row(text=body)))
    batch=f.poll();assert batch['events'][0]['text']==body
    now[0]=105.;assert f.poll()['connection']=='live'
    now[0]=105.001;assert f.poll()['connection']=='disconnected'
    assert f.ack(batch['batch_id'])=={'acknowledged':True}
    assert f.poll()['events']==[]


def test_fractional_completion_gets_exactly_five_seconds_not_a_rounded_shorter_gate():
    now=[1000.9];f=VisibleFeed(lambda:None,clock=lambda:now[0],background=False)
    f.accept(snapshot())
    assert type(f.poll()['heartbeat_at']) is int
    now[0]=1005.8
    assert f.poll()['connection']=='live'
    now[0]=1005.9
    assert f.poll()['connection']=='live'
    now[0]=1005.901
    assert f.poll()['connection']=='disconnected'


@pytest.mark.parametrize('invalid',[1000.8,float('nan'),float('inf'),-float('inf')])
def test_fractional_freshness_rejects_clock_rollback_and_nonfinite_now(invalid):
    now=[1000.9];f=VisibleFeed(lambda:None,clock=lambda:now[0],background=False)
    f.accept(snapshot());now[0]=invalid
    assert f.poll()['connection']=='disconnected'


@pytest.mark.parametrize('invalid',[float('nan'),float('inf'),-float('inf')])
def test_nonfinite_completed_observation_clears_existing_proof(invalid):
    now=[1000.9];f=VisibleFeed(lambda:None,clock=lambda:now[0],background=False)
    f.accept(snapshot());now[0]=invalid
    with pytest.raises(ValueError,match='invalid_observation_clock'):f.accept(snapshot())
    now[0]=1001.
    assert f.poll()['connection']=='disconnected'


def test_slow_failed_read_keeps_backoff_and_cannot_renew_live_proof(monkeypatch):
    from tools.companion_events import visible_feed as module
    now=[100.]
    def reject():
        now[0]+=4.
        raise ValueError('unusable_snapshot')
    f=VisibleFeed(reject,clock=lambda:now[0],background=False)
    f.accept(snapshot())
    monkeypatch.setattr(module.time,'monotonic',lambda:now[0])
    waits=[]
    def wait(delay):
        waits.append(delay);f._stop.set()
    monkeypatch.setattr(f._stop,'wait',wait)
    f._watch()
    assert waits==[1.] and f._heartbeat==0
    assert f.poll()['connection']=='disconnected'


def test_snapshot_diagnostics_are_rate_limited_by_monotonic_time(caplog,monkeypatch):
    from tools.companion_events import visible_feed as module
    now=[10.];monkeypatch.setattr(module.time,'monotonic',lambda:now[0])
    f=feed()
    with caplog.at_level('WARNING',logger=module.__name__):
        f._log_snapshot(snapshot(live='unknown'),.4)
        now[0]=19.999;f._log_snapshot(snapshot(live='unknown'),3.)
        now[0]=20.;f._log_snapshot(snapshot(live='unknown'),.4)
    assert len([r for r in caplog.records if ' snapshot ' in r.getMessage()])==2


def test_normal_warm_snapshots_are_quiet_but_slow_live_reads_are_observable(caplog):
    from tools.companion_events import visible_feed as module
    f=feed()
    with caplog.at_level('WARNING',logger=module.__name__):
        for state in ('live','offline'):f._log_snapshot(snapshot(live=state),.4)
        assert not caplog.records
        f._log_snapshot(snapshot(),2.)
    assert len(caplog.records)==1 and 'state=live elapsed_ms=2000' in caplog.text


def test_row_and_uid_diagnostics_only_emit_fixed_counts_not_identity_or_text(caplog):
    from tools.companion_events import visible_feed as module
    private='PRIVATE_VIEWER_AND_BODY'
    value=snapshot(row(text=private),row('ia2:-2',kind='gift',quantity=None,text=private))
    value['diagnostic']={'uid_interface_failed':2,'uid_missing':private,'uid_ok':0,
        'viewer_proxy_registered':1,'raw_uid':private}
    f=feed()
    with caplog.at_level('WARNING',logger=module.__name__):f._log_snapshot(value,2.1)
    assert 'comment_rows=1 gift_rows=1 entrance_rows=0 notice_rows=0' in caplog.text
    assert 'unknown_gift_rows=1 stable_viewer_rows=0' in caplog.text
    assert 'uid_interface_failed=2' in caplog.text and 'uid_missing=-1' in caplog.text
    assert private not in caplog.text and 'raw_uid' not in caplog.text


@pytest.mark.parametrize('typed_first',[True,False])
@pytest.mark.parametrize('typed_nickname',['Viewer :',''])
def test_typed_and_template_gift_representation_changes_keep_one_combo(monkeypatch,typed_first,typed_nickname):
    from tools.companion_events import visible_native as native,gift_catalog
    monkeypatch.setattr(gift_catalog,'load_prices',lambda _:{'小心心':1})
    config={'prefix':'/private/prefix','gift_catalog':'/private/prefix/drive_c/users/fixture/AppData/Roaming/webcast_mate/WBStore/giftStore.json'}
    def version(typed,count):
        value=snapshot(row(kind='gift',text=f'送出 小心心 x{count}',quantity=None))
        value['rows'][0]['nickname']=typed_nickname if typed else 'Viewer'
        if typed and not typed_nickname:value['rows'][0]['text']='Viewer '+value['rows'][0]['text']
        spans=[{'kind':'name','text':'小心心'}]
        if typed:spans.append({'kind':'count','text':f'x{count}'})
        native.gift_values(value,config,{'ia2:-1':spans})
        return value
    f=feed();f.accept(snapshot());f.accept(version(typed_first,1))
    first=f.poll();assert first['events'][0]['quantity']==1
    combo=first['events'][0]['combo_key'];f.ack(first['batch_id'])
    f.accept(version(not typed_first,1));assert f.poll()['events']==[]
    f.accept(version(typed_first,2));second=f.poll()
    assert second['events'][0]['quantity']==2 and second['events'][0]['combo_key']==combo
    f.ack(second['batch_id']);f.accept(version(not typed_first,2))
    assert f.poll()['events']==[]


def test_timeout_progress_logging_is_fixed_rate_limited_and_never_contains_rows(caplog,monkeypatch):
    from tools.companion_events import visible_feed as module
    from tools.companion_events.visible_native import ReaderRejected
    now=[10.];monkeypatch.setattr(module.time,'monotonic',lambda:now[0])
    f=feed();error=ReaderRejected('native_timeout')
    error.native_progress={'phase':'public','step':'name','nodes':68,'public_panels':2}
    with caplog.at_level('WARNING',logger=module.__name__):
        f._failed_read(error)
        now[0]=19.9;f._failed_read(error)
        now[0]=20.;f._failed_read(error)
        now[0]=30.;error.native_progress['text']='PRIVATE_ROW_AND_PATH';f._failed_read(error)
    messages=[r.getMessage() for r in caplog.records if ' step=name ' in r.getMessage()]
    assert len(messages)==2 and all('phase=public step=name nodes=68 public_panels=2 trace_limited=0' in x for x in messages)
    assert 'PRIVATE' not in caplog.text and f.poll()['events']==[]


def test_first_native_timeout_keeps_progress_after_recent_unknown_snapshot(caplog,monkeypatch):
    from tools.companion_events import visible_feed as module
    from tools.companion_events.visible_native import ReaderRejected
    now=[10.];monkeypatch.setattr(module.time,'monotonic',lambda:now[0]);f=feed()
    error=ReaderRejected('native_timeout')
    error.native_progress={'phase':'public','step':'name','nodes':68,'public_panels':2}
    with caplog.at_level('WARNING',logger=module.__name__):
        f._log_snapshot(snapshot(live='unknown'),.9)
        now[0]=11.;f._failed_read(error)
        now[0]=12.;f._failed_read(error)
    assert len(caplog.records)==2
    assert 'unavailable reason=native_timeout failures=1 phase=public step=name nodes=68' in caplog.text


def test_exited_helper_transport_is_logged_without_creating_live_or_events(caplog):
    from tools.companion_events import visible_feed as module
    from tools.companion_events.visible_native import ReaderRejected
    f=feed();error=ReaderRejected('native_timeout')
    error.native_transport={'returncode':0,'summary_frames':1}
    with caplog.at_level('WARNING',logger=module.__name__):f._failed_read(error)
    assert 'helper_returncode=0 summary_frames=1' in caplog.text
    assert f.poll()['connection']=='disconnected' and f.poll()['events']==[]


def test_oversized_public_text_is_dropped_whole_instead_of_hiding_its_suffix():
    f=feed();f.accept(snapshot())
    f.accept(snapshot(row(text='字'*4001)))
    assert f.poll()['events']==[] and f.poll()['degraded'] is True


def test_queue_loss_stays_degraded_until_new_observation_boundary():
    f=feed();f.accept(snapshot())
    for batch in range(17):
        current=snapshot(*(row(f'ia2:-{batch*32+i+1}') for i in range(32)))
        f.accept(current)
    assert len(f._queue)==512 and f.poll()['degraded'] is True
    f.accept(current)
    assert f.poll()['degraded'] is True  # A successful read does not undo lost rows.
    current['live_state']='offline';f.accept(current)
    current['live_state']='live';f.accept(current)
    assert f.poll()['degraded'] is False and f.poll()['events']==[]


def test_full_batches_survive_slow_reads_delayed_ack_and_short_identity_safe_gaps():
    from tools.companion_events.visible_native import ReadTemporarilyUnavailable
    now=[1000.9]
    f=VisibleFeed(lambda:None,clock=lambda:now[0],background=False)
    f.accept(snapshot())
    delivered=set();counts={'comment':0,'gift':0,'entrance':0};pending=None
    def drain():
        nonlocal pending
        while (batch:=validate(f.poll()))['events']:
            assert not batch['degraded'] and len(batch['events'])<=32
            for event in batch['events']:
                assert event['event_id'] not in delivered
                delivered.add(event['event_id']);counts[event['kind']]+=1
                assert event['viewer_key'] in ('a'*64,'b'*64)
            assert not f.ack('wrong-batch')['acknowledged']
            assert f.poll()==batch
            assert f.ack(batch['batch_id'])['acknowledged']
        pending=None
    for revision in range(1,65):
        # A complete virtual read taking 4.9s stays inside the exact 5s gate.
        now[0]+=4.9
        assert f.poll()['connection']=='live'
        rows=[]
        for slot in range(32):
            kind='gift' if slot%8==0 else 'entrance' if slot%8==1 else 'comment'
            text=f'synthetic {revision}/{slot}'
            if slot%8==2:text='点歌 synthetic song '+str(revision)
            item=row(f'ia2:-{slot+1}',kind=kind,text=text,
                quantity=revision if kind=='gift' else None,price=1 if kind=='gift' else None)
            item['viewer_key']=('a' if slot%2 else 'b')*64
            if kind=='gift':item['gift_identity']='c'*64
            rows.append(item)
        f.accept(snapshot(*rows))
        batch=validate(f.poll())
        if pending is not None:
            assert batch['batch_id']==pending['batch_id'] and batch['events']==pending['events']
        else:pending=batch
        if revision in (16,32):
            heartbeat=batch['heartbeat_at']
            if revision==16:f.accept(snapshot(*rows,live='unknown'))
            else:f._failed_read(ReadTemporarilyUnavailable('native_timeout','a'*64))
            assert f.poll()['events']==[] and f.poll()['heartbeat_at']==heartbeat
            now[0]+=.1
            f.accept(snapshot(*rows))
            restored=f.poll()
            assert restored['batch_id']==pending['batch_id'] and restored['events']==pending['events']
        assert len(f._queue)<=128
        if revision%4==0:drain()
    drain()
    assert counts=={'comment':1536,'gift':256,'entrance':256}
    assert len(delivered)==2048 and f._queue==[] and len(f.reader._seen)==32
    assert len(f._gift_tracks)==4 and f.poll()['degraded'] is False
