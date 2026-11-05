"""Pure connector doubles; importing the adapter never starts Wine or a service."""
from copy import deepcopy
import pytest
from capabilities.broadcast_adapter import BroadcastAdapter


def feed():
    return {'connection':'live','source_instance':'fixture','room_key':'a'*64,'heartbeat_at':1000,
            'degraded':False,'batch_id':'one','events':[{'event_id':'one','kind':'gift',
            'username':'观众','text':'普通礼物','quantity':3,'received_at':1000,'combo_key':'b'*64}]}


class Source:
    def __init__(self,value): self.value=value; self.calls=[]; self.closed=False
    def poll(self): self.calls.append('poll'); return deepcopy(self.value)
    def ack(self,batch): self.calls.append(batch); return {'acknowledged':batch=='one'}
    def close(self): self.closed=True


def test_disabled_adapter_is_disconnected_and_does_not_need_a_connector(tmp_path):
    adapter=BroadcastAdapter(tmp_path)
    assert adapter.poll()['connection']=='disconnected'
    assert adapter.poll()['events']==[]
    assert adapter.ack('not-known')=={'acknowledged':False}
    adapter.close()
    with pytest.raises(ValueError,match='broadcast_source_closed'): adapter.poll()


def test_only_fixed_event_schema_crosses_port_and_ack_does_not_invent_success(tmp_path):
    source=Source(feed());adapter=BroadcastAdapter(tmp_path,connector=source)
    assert adapter.poll()==feed()
    assert adapter.ack('other')=={'acknowledged':False}
    assert adapter.ack('one')=={'acknowledged':True}
    adapter.close();assert source.closed


def test_confirmed_gift_price_crosses_the_existing_port_without_changing_quantity(tmp_path):
    value=feed();value['events'][0]['gift_unit_price']=10
    assert BroadcastAdapter(tmp_path,connector=Source(value)).poll()==value


@pytest.mark.parametrize('price',[True,0,-1,None,1.5,1_000_000_001])
def test_invalid_or_unconfirmed_gift_price_is_not_accepted(tmp_path,price):
    value=feed();value['events'][0]['gift_unit_price']=price
    with pytest.raises(ValueError,match='^invalid_broadcast_feed$'):
        BroadcastAdapter(tmp_path,connector=Source(value)).poll()


def test_visible_backend_is_explicit_and_construction_never_starts_native_io(tmp_path,monkeypatch):
    import sys,types
    created=[]
    class Native:
        def __init__(self,root,manifest): created.append((root,manifest))
        def __call__(self): pytest.fail('constructor must not read native UI')
        def close(self): pass
    monkeypatch.setitem(sys.modules,'tools.companion_events.visible_native',types.SimpleNamespace(NativeSnapshot=Native))
    manifest=str(tmp_path/'private-reader.json')
    adapter=BroadcastAdapter(tmp_path,{'companion_events':{'enabled':True,'backend':'visible_ui','reader_manifest':manifest}})
    assert created==[(tmp_path,manifest)] and adapter._source.__class__.__name__=='VisibleFeed'
    adapter.close()


@pytest.mark.parametrize('field,value', [('degraded',0),('heartbeat_at',True),('heartbeat_at',1.5),
    ('room_key','raw-room-id'),('connection','connected'),('cookie','PRIVATE_CANARY'),
    ('events',{}),('batch_id','')])
def test_bad_receipts_are_rejected_without_echoing_values(tmp_path,field,value):
    invalid=feed();invalid[field]=value
    with pytest.raises(ValueError,match='^invalid_broadcast_feed$'):
        BroadcastAdapter(tmp_path,connector=Source(invalid)).poll()


@pytest.mark.parametrize('field,value',[('quantity',True),('quantity',10001),('received_at',0),
    ('received_at',1.5),('username','字'*81),('text','字'*4001),('cookie','PRIVATE_CANARY'),
    ('kind','private_chat'),('viewer_key','nickname')])
def test_bad_event_is_rejected_before_the_rust_port(tmp_path,field,value):
    invalid=feed();invalid['events'][0][field]=value
    with pytest.raises(ValueError,match='^invalid_broadcast_feed$'):
        BroadcastAdapter(tmp_path,connector=Source(invalid)).poll()


def test_ack_and_exceptions_cannot_echo_credentials(tmp_path):
    class Broken:
        def poll(self): raise ValueError('PRIVATE_CANARY')
        def ack(self,_): return {'acknowledged':1,'token':'PRIVATE_CANARY'}
        def close(self): pass
    adapter=BroadcastAdapter(tmp_path,connector=Broken())
    with pytest.raises(ValueError,match='^broadcast_source_unavailable$'): adapter.poll()
    with pytest.raises(ValueError,match='^invalid_broadcast_feed$'): adapter.ack('one')
    for invalid in ('', 'a'*97, None, '\n'):
        with pytest.raises(ValueError,match='^invalid_broadcast_batch$'): adapter.ack(invalid)
