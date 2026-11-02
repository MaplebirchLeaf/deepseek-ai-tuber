"""Route native chat tools; the original handler owns reply filtering and output."""
from utils.song_requests import SongRequests

# An intentional game cancellation skips templates and alarms; a model's None does not.
SKIP_CHAT_REPLY = object()


def dispatch_chatgpt(handle, data, *, runtime=None, runtime_epoch=None):
    """Keep game, music, and ordinary chat priority without adding a model turn."""
    if runtime is not None:
        runtime_epoch = runtime.capture({}) if runtime_epoch is None else runtime_epoch
        if runtime_epoch is None or not runtime.accepts(runtime_epoch):
            return SKIP_CHAT_REPLY
    config = handle.config
    pet_only = config.get('stage', 'cast') == 'pet'
    adapter = getattr(handle, 'small_chatgpt', None) if pet_only else getattr(handle, 'chatgpt', None)
    if pet_only:
        if adapter is None:
            return SKIP_CHAT_REPLY
        data['_reply_speaker'] = 'pet'
    def public_reply(value):
        if pet_only and isinstance(value, str) and value.strip() == '<silent/>':
            return SKIP_CHAT_REPLY
        return value
    agent = getattr(handle, 'game_agent', None)
    music_control = (config.get('music_agent', 'enable')
                     and SongRequests.is_control_command(data.get('ori_content', data['content'])))
    if config.get('game_agent', 'enable') and agent is None and not pet_only:
        return SKIP_CHAT_REPLY
    if (not pet_only and agent is not None and agent.enabled and not music_control
            and getattr(agent, 'mode', 'auto') == 'auto'):
        reply = agent.respond(data['username'], data['content'], config.get('chatgpt', 'preset') or '',
                              expected_epoch=data.get('_game_ingest_epoch'),
                              runtime=runtime, runtime_epoch=runtime_epoch)
        if reply is None:
            return SKIP_CHAT_REPLY
        if not getattr(reply, 'speak', True):
            return SKIP_CHAT_REPLY
        data['_game_epoch'] = reply.epoch
        return reply.text
    if config.get('music_agent', 'enable') and (not pet_only or music_control):
        from utils.music_agent import MusicAgent
        music = getattr(handle, 'music_agent', None)
        if music is None or music.adapter is not adapter or music.songs is not handle.song_requests:
            music = handle.music_agent = MusicAgent(config.get('music_agent') or {},
                                                   handle.song_requests, adapter)
        return public_reply(music.respond(data['username'], data['content'], runtime=runtime, epoch=runtime_epoch))
    return public_reply(adapter.get_gpt_resp(data['username'], data['content']))
