"""Forward facts to the existing local stage; no LLM calls or extra scheduler."""


def notify_interaction(config, common, kind, data):
    if not config.get('web_captions_printer', 'enable'):
        return
    url = config.get('web_captions_printer', 'api_ip_port')
    if not url:
        return
    text = str(data.get('content', ''))
    if kind == 'gift':
        text = f"{data.get('gift_name', '礼物')} × {data.get('num', 1)}"
    common.notify_stage(url, '/interaction', {
        'kind': kind, 'username': str(data.get('username', '朋友'))[:24], 'text': text[:160],
    })
