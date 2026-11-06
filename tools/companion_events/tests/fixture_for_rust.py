"""Offline synthetic UI receipts for the Rust boundary test, never production I/O."""
import json
import tempfile
from pathlib import Path

from capabilities.broadcast_adapter import validate
from tools.companion_events.visible_feed import VisibleFeed
from tools.companion_events.visible_native import ReadTemporarilyUnavailable, gift_values, parse_frames


def row(identifier, kind, text):
    return dict(row_id=identifier, kind=kind, nickname='合成观众', text=text,
                quantity=None, self=None, value_diamonds=None, viewer_uid='9007199254740993')


def snapshot(item=None, count=None):
    frames=[{'identity':{'hwnd':'0x100ac','windows_pid':32}},
            {'panel':'comments','bounds_valid':True,'bounds':[1,2,300,400],'unique_id':-40},
            {'panel':'gifts','bounds_valid':True,'bounds':[1,2,300,100],'unique_id':-41},
            {'control_anchor':{'group_id':-339,'button_id':-337}}]
    if item is not None:
        frame={'row':item,'complete':True}
        if count is not None:
            frame['gift_spans']=[{'kind':'name','text':'小心心'},{'kind':'name','text':f'x{count}'}]
        frames.append(frame)
    frames.append({'summary':{'start_button':False,'end_button':True,
        'live_state_source':'companion_main_live_control','control_verified':True,
        'control_groups':1,'control_buttons':1,'control_cache_hit':0}})
    spans={}
    result=parse_frames(b'\n'.join(json.dumps(frame).encode() for frame in frames),
                        {10:'100'},'a'*64,gift_out=spans)
    gift_values(result,config,spans)
    return result


with tempfile.TemporaryDirectory(prefix='synthetic-visible-contract-') as temporary:
    prefix=Path(temporary)
    catalog=prefix/'drive_c/users/viewer/AppData/Roaming/webcast_mate/WBStore/giftStore.json'
    catalog.parent.mkdir(parents=True)
    catalog.write_text(json.dumps({'giftStore':{'giftList':{'463':
        {'id':463,'name':'小心心','diamond_count':1}}}}))
    config={'prefix':str(prefix),'gift_catalog':str(catalog)}
    feed=VisibleFeed(lambda:None,clock=lambda:1000,background=False)
    feed.accept(snapshot())
    batches=[]
    for index,(item,count) in enumerate([(row('ia2:-1','gift','送出 小心心 x1'),1),
                       (row('ia2:-1','gift','送出 小心心 x2 首次送礼'),2),
                       (row('ia2:-2','entrance','来了'),None),
                       (row('ia2:-3','comment','来了'),None),
                       (row('ia2:-4','comment','点歌 let me go'),None),
                       (row('ia2:-5','comment','正常开头 PRIVATE_CANARY'),None)]):
        view=snapshot(item,count)
        if index==1:
            feed._failed_read(ReadTemporarilyUnavailable('native_timeout',view['identity']))
            assert feed.poll()['connection']=='disconnected' and not feed.poll()['events']
        feed.accept(view)
        batch=validate(feed.poll())
        batches.append(batch)
        assert feed.ack(batch['batch_id'])['acknowledged']
    feed.close()
    print(json.dumps({'simulation':True,'batches':batches},ensure_ascii=False))
