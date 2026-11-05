import json
import os
from tools.companion_events.gift_catalog import load_prices


def catalogue(tmp_path, gifts):
    path=tmp_path/'giftStore.json'
    path.write_text(json.dumps({'giftStore':{'giftList':gifts}}))
    return path


def test_exact_name_consensus_uses_saved_diamonds_without_matching_other_bundles(tmp_path):
    path=catalogue(tmp_path, {'1':{'id':463,'name':'小心心','diamond_count':1},
        '2':{'id':15012,'name':'小心心','diamond_count':1},
        '3':{'id':887,'name':'1314个小心心','diamond_count':1314}})
    prices=load_prices(path)
    assert prices=={'小心心':1,'1314个小心心':1314}
    assert prices.get('送出小心心') is None


def test_conflict_or_invalid_same_name_never_produces_a_price(tmp_path):
    for bad in (True,None,0,2,'1'):
        path=catalogue(tmp_path, {'1':{'id':1,'name':'小心心','diamond_count':1},
            '2':{'id':2,'name':'小心心','diamond_count':bad}})
        assert '小心心' not in load_prices(path)


def test_stale_or_future_catalogue_and_symlinks_are_not_trusted(tmp_path):
    path=catalogue(tmp_path, {'1':{'id':1,'name':'小心心','diamond_count':1}})
    os.utime(path,(1000,1000))
    assert load_prices(path,now=1000+86401)=={}
    assert load_prices(path,now=999)=={}
    link=tmp_path/'link.json';link.symlink_to(path)
    import pytest
    with pytest.raises(ValueError):load_prices(link,now=1000)
