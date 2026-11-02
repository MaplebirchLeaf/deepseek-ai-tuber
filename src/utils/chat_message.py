"""Normalize original LLM callbacks for both management interfaces."""


def callback_message(payload):
    if not isinstance(payload, dict):
        raise ValueError('聊天回调必须是对象。')
    if payload.get('type') != 'llm':
        return None
    data = payload.get('data')
    if not isinstance(data, dict) or data.get('content_type') not in ('question', 'answer'):
        raise ValueError('聊天回调格式无效。')
    if not all(isinstance(data.get(key), str) for key in ('content', 'username', 'type', 'timestamp')):
        raise ValueError('聊天回调需要文本内容、名称和时间。')
    question = data['content_type'] == 'question'
    return {'content': data['content'], 'name': data['username'] if question else data['type'],
            'stamp': data['timestamp'], 'avatar': None if question else '/favicon.ico'}
