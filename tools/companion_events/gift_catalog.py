"""Prices from the owned Companion's saved public gift catalogue, never guesses."""
import json
import stat
import time
from pathlib import Path

from tools.companion_local.source import _read_store, _object, _invalid_constant


def load_prices(path, *, now=None, max_age=86400):
    """Return exact-name consensual prices; stale/ambiguous catalogues give none.

    Several gift IDs can have the same displayed name. Every matching entry
    must carry the same positive diamond_count; a missing/invalid/conflicting
    entry makes that name unusable. No alias, substring or currency conversion.
    """
    path = Path(path)
    now = time.time() if now is None else now
    before = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('gift_catalog_not_regular')
    if not 0 <= now-before.st_mtime <= max_age:
        return {}
    raw = _read_store(path)
    after = path.stat(follow_symlinks=False)
    if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
        return {}
    root = json.loads(raw, object_pairs_hook=_object, parse_constant=_invalid_constant)
    store = root.get('giftStore') if type(root) is dict else None
    gifts = store.get('giftList') if type(store) is dict else None
    if type(gifts) is not dict or len(gifts)>10000:
        return {}
    prices, invalid = {}, set()
    for item in gifts.values():
        if type(item) is not dict:
            continue
        name, price = item.get('name'), item.get('diamond_count')
        if type(name) is not str or not 0<len(name)<=256 or any(ord(c)<32 for c in name):
            continue
        if (type(item.get('id')) is not int or item['id']<=0 or type(price) is not int
                or not 1<=price<=1_000_000_000 or name in prices and prices[name]!=price):
            invalid.add(name)
        else:
            prices[name] = price
    return {name:price for name,price in prices.items() if name not in invalid}
