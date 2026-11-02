from urllib.parse import urljoin
from loguru import logger

from utils.common import Common
from utils.broadcast_guard import BroadcastGuard

common = Common()

# 发送消息给洛曦 直播弹幕助手
async def send_msg_to_live_comment_assistant(config_data: dict, msg: str):
    if BroadcastGuard().filter(msg) is None:
        return None
    try:
        API_URL = urljoin(config_data["api_ip_port"], '/send_text')
        data = {
            "text": msg,
        }
        resp_json = await common.send_async_request(API_URL, "POST", data)
        return resp_json
    except Exception as e:
        logger.error(f'公开转发失败 type={type(e).__name__}')
        return None
