"""Small, explicit memory settings. No embeddings or automatic fact extraction."""


def memory_settings(value=None):
    value = value or {}
    turns = int(value.get('max_turns', 12))
    if not 1 <= turns <= 50:
        raise ValueError('短期记忆轮数必须为 1–50。')
    facts = str(value.get('facts', ''))
    replies = value.get('quick_replies') or {}
    if len(facts) > 6000:
        raise ValueError('长期记忆词库最多 6000 字符。')
    if not isinstance(replies, dict) or len(replies) > 100:
        raise ValueError('快捷回答须为触发词和回答的对应表，最多 100 条。')
    if any(not isinstance(k, str) or not k.strip() or len(k) > 160
           or not isinstance(v, str) or not v.strip() or len(v) > 1000
           for k, v in replies.items()):
        raise ValueError('快捷回答触发词限 160 字符，回答限 1000 字符，均不能为空。')
    return {'enabled': bool(value.get('enabled', True)),
            'persist': bool(value.get('persist', False)), 'max_turns': turns,
            'facts': facts, 'quick_replies': dict(replies)}


def parse_replies(text):
    result = {}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        key, separator, answer = line.partition('=>')
        key, answer = key.strip(), answer.strip()
        if not separator or not key or not answer:
            raise ValueError(f'第 {n} 行请按「触发词 => 回答」填写。')
        if key in result:
            raise ValueError(f'第 {n} 行的触发词重复。')
        result[key] = answer
    return memory_settings({'quick_replies': result})['quick_replies']
