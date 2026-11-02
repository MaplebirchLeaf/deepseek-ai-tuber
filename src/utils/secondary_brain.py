"""Build the optional small character on the original adapter and shared budget."""
from copy import deepcopy

from utils.gpt_model.chatgpt import Chatgpt
from utils.stage_settings import SMALL_PERSONA


def create_small_brain(config, primary_adapter):
    """Return an independent conversational adapter; scheduling belongs to the core."""
    small = config.get('small_character') or {}
    if not isinstance(small, dict):
        raise ValueError('小角色配置必须是对象。')
    autonomy = small.get('autonomy') or {}
    if not isinstance(autonomy, dict):
        raise ValueError('小角色自主设置必须是对象。')
    if autonomy.get('enabled') is not True:
        return None
    if primary_adapter is None:
        raise ValueError('主角色模型接口尚未就绪。')

    data = deepcopy(primary_adapter.data_chatgpt)
    data.update(name=small.get('name', '小鲸鱼'), preset=small.get('preset', SMALL_PERSONA),
                character_id=small.get('character_id', 'pet'), channel=small.get('channel', 'live'),
                memory=deepcopy(small.get('memory') or {}))
    if not isinstance(data['preset'], str) or not data['preset'].strip():
        raise ValueError('小角色需要有效的独立人设。')
    if (str(data['character_id']), str(data['channel'])) == (
            primary_adapter.character_id, primary_adapter.channel):
        raise ValueError('小角色的记忆范围不能与主角色相同。')

    adapter = Chatgpt(deepcopy(primary_adapter.data_openai), data)
    adapter.broadcast_guard = primary_adapter.broadcast_guard
    adapter.runtime_control = getattr(primary_adapter, 'runtime_control', None)
    # Keep the current primary allowance and its lock, including later budget updates.
    adapter._reserve_request = primary_adapter._reserve_request
    return adapter
