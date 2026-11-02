import threading
import os
from collections import OrderedDict
from copy import deepcopy
from functools import wraps
import openai
from packaging import version

from utils.common import Common
from utils.my_log import logger
from utils.character_memory import memory_settings
from utils.runtime_store import get_store
from utils.broadcast_guard import BroadcastGuard


_UNSET_EPOCH = object()


def _runtime_turn(method):
    """Nested compatibility retries belong to the same logical generation."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        previous = getattr(self._runtime_context, 'epoch', _UNSET_EPOCH)
        if previous is _UNSET_EPOCH:
            self.reset_broadcast_blocked()
            runtime = getattr(self, 'runtime_control', None)
            self._runtime_context.epoch = runtime.capture({}) if runtime is not None else None
        try:
            if not self._runtime_request_is_current():
                return None
            return method(self, *args, **kwargs)
        finally:
            if previous is _UNSET_EPOCH:
                self._runtime_context.__dict__.pop('epoch', None)
            else:
                self._runtime_context.epoch = previous
    return wrapped


class Chatgpt:
    # 设置会话初始值
    # session_config = {'msg': [{"role": "system", "content": config_data['chatgpt']['preset']}]}
    session_config = {}
    # Each instance owns its sessions; role/channel boundaries also apply on disk.
    MAX_SESSIONS = 10000
    current_key_index = 0
    data_openai = {}
    data_chatgpt = {}
    # 这几个采样参数以前只写进 config.json、UI 上也能改，但请求里从来没带过，
    # 调温度、调 max_tokens 都等于没动。现在统一从这里取。
    SAMPLING_KEYS = ("temperature", "max_tokens", "top_p", "presence_penalty", "frequency_penalty")

    def __init__(self, data_openai, data_chatgpt):
        self.common = Common()
        self.sessions = OrderedDict()
        self.sessions_lock = threading.Lock()
        self.turn_lock = threading.RLock()
        # 仅当前适配器记住上游拒绝的参数，不影响其他供应商实例。
        self.unsupported_sampling = set()
        self.memory = memory_settings(data_chatgpt.get('memory'))
        self.character_id = str(data_chatgpt.get('character_id', 'main'))
        self.channel = str(data_chatgpt.get('channel', 'live'))
        self.memory_store = get_store() if self.memory['enabled'] and self.memory['persist'] else None
        # 设置会话初始值
        self.session_config = {'msg': [{"role": "system", "content": data_chatgpt["preset"]}]}
        if self.memory['facts'].strip():
            self.session_config['msg'][0]['content'] += '\n\n人工维护的长期记忆词库：\n' + self.memory['facts']
        self.data_openai = data_openai
        self.data_chatgpt = data_chatgpt
        self.request_count = 0
        self.request_lock = threading.Lock()
        self._runtime_context = threading.local()
        self._broadcast_context = threading.local()
        self.broadcast_guard = BroadcastGuard()
        self.last_tool_completion = {}

    @property
    def broadcast_blocked(self):
        return getattr(self._broadcast_context, 'blocked', False)

    def reset_broadcast_blocked(self):
        self._broadcast_context.blocked = False

    def filter_broadcast_text(self, text):
        value = self.broadcast_guard.filter(text)
        if value is None:
            self._broadcast_context.blocked = True
        return value

    def _safe_turn(self, question, answer):
        return (self.filter_broadcast_text(question) is not None
                and self.filter_broadcast_text(answer) is not None)

    def _safe_messages(self, messages):
        return all(self.filter_broadcast_text(item['content']) is not None
                   for item in messages if item.get('role') in ('user', 'assistant')
                   and isinstance(item.get('content'), str))

    def _scrub_session(self, session):
        """Drop a whole old turn if either side is now private; keep system context."""
        history, clean, index = session['msg'][2:], [], 0
        while index < len(history):
            group = history[index:index + 2]
            paired = (len(group) == 2 and group[0].get('role') == 'user'
                      and group[1].get('role') == 'assistant')
            if not paired:
                group = group[:1]
            if all(self.broadcast_guard.filter(item.get('content')) is not None for item in group):
                clean.extend(group)
            index += len(group)
        session['msg'][2:] = clean

    def get_api_keys(self):
        key = os.environ.get('DEEPSEEK_API_KEY') or os.environ.get('OPENAI_API_KEY')
        values = [key] if key else (self.data_openai.get('api_key') or [])
        if isinstance(values, str):
            values = [values]
        return [value.strip() for value in values if isinstance(value, str) and value.strip()]

    def reserve_request(self):
        runtime = getattr(self, 'runtime_control', None)
        if runtime is None:
            return self._reserve_request()
        with runtime.lock:
            return self._runtime_request_is_current() and self._reserve_request()

    def _runtime_epoch(self):
        epoch = getattr(self._runtime_context, 'epoch', _UNSET_EPOCH)
        if epoch is _UNSET_EPOCH:
            runtime = getattr(self, 'runtime_control', None)
            return runtime.capture({}) if runtime is not None else None
        return epoch

    def _runtime_request_is_current(self):
        runtime = getattr(self, 'runtime_control', None)
        should_yield = getattr(self._runtime_context, 'should_yield', None)
        return ((runtime is None or runtime.accepts(self._runtime_epoch()))
                and (should_yield is None or not should_yield()))

    def _reserve_request(self):
        with self.request_lock:
            limit = self.data_chatgpt.get('request_limit', 0)
            if limit and self.request_count >= limit:
                logger.warning('本次真实模型测试已达到请求上限，未继续调用。')
                return False
            self.request_count += 1
            return True


    # chatgpt相关
    @_runtime_turn
    def chat(self, msg, sessionid):
        with self.turn_lock:
            return self._chat(msg, sessionid)

    def _chat(self, msg, sessionid):
        """
        ChatGPT 对话函数
        :param msg: 用户输入的消息
        :param sessionid: 当前会话 ID
        :return: ChatGPT 返回的回复内容
        """
        session = pending_question = None
        committed = []
        try:
            if (self.filter_broadcast_text(msg) is None
                    or self.filter_broadcast_text(str(sessionid)) is None):
                return None
            runtime = getattr(self, 'runtime_control', None)
            runtime_epoch = self._runtime_epoch()
            if runtime is not None and runtime_epoch is None:
                return None
            # 获取当前会话
            session = self.get_chat_session(sessionid)

            # 将用户输入的消息添加到会话中
            pending_question = {"role": "user", "content": msg}
            session['msg'].append(pending_question)

            # 添加当前时间到会话中
            session['msg'][1] = {"role": "system", "content": "current time is:" + self.common.get_bj_time()}

            # 调用 ChatGPT 接口生成回复消息
            message = self.memory['quick_replies'].get(msg.strip())
            if message is None:
                message = self.chat_with_gpt(session['msg'])

            if message is None:
                return None

            if self.filter_broadcast_text(message) is None:
                return None

            # 如果返回的消息包含最大上下文长度限制，则删除超长上下文并重试
            if message.__contains__("This model's maximum context length is 409"):
                if runtime is not None:
                    logger.warning('模型调用停止：reason=context_overflow retry=false')
                    return None
                # 只丢对话轮次，留着开头两条 system（预设人设 + 当前时间）。
                # 原来删的是 [0:3]，把两条 system 和刚加的 user 全删了，重试那次
                # 给只有 1 个元素的列表做 msg[1] = ... 直接 IndexError，
                # 撞上上下文超长就永远只会返回 None
                del session['msg'][2:]
                # 重试那一次自己会把 assistant 回复写回会话，所以这里必须直接返回，
                # 再往下走会又 append 一遍，历史里留下两条一模一样的回复
                return self.chat(msg, sessionid)

            # Network waits above never hold the runtime cancellation lock.
            def remember():
                if not self._runtime_request_is_current() or self._save_turn(sessionid, msg, message) is False:
                    committed.append(False)
                    return
                session['msg'].append({"role": "assistant", "content": message})
                committed.append(True)
                self._trim_session(session)
            if runtime is not None:
                if not runtime.guard_generation(runtime_epoch, remember):
                    return None
            else:
                remember()
            if committed == [False]:
                return None

            # 输出会话 ID 和 ChatGPT 返回的回复消息
            logger.info("会话ID: " + str(sessionid))
            logger.debug("ChatGPT返回内容: ")
            logger.debug(message)

            # 返回 ChatGPT 返回的回复消息
            return message

        # 捕获异常并打印堆栈跟踪信息
        except Exception as error:
            logger.error(f'对话处理失败：{type(error).__name__}')
            return None
        finally:
            if committed != [True]:
                self._discard_pending_question(session, pending_question)


    def get_chat_session(self, sessionid):
        """
        获取指定 ID 的会话，如果不存在则创建一个新的会话
        :param sessionid: 会话 ID
        :return: 指定 ID 的会话
        """
        sessionid = str(sessionid)
        with self.sessions_lock:
            session = self.sessions.get(sessionid)
            if session is not None:
                self._scrub_session(session)
                # 用过就挪到末尾，淘汰时丢的是最久没开口的观众，不是最早进直播间的那个
                self.sessions.move_to_end(sessionid)
                return session

            config = deepcopy(self.session_config)
            config['id'] = sessionid
            config['msg'].append({"role": "system", "content": "current time is:" + self.common.get_bj_time()})
            if self.memory_store is not None:
                for question, answer in self.memory_store.conversation_history(
                        self.character_id, self.channel, sessionid, self.memory['max_turns']):
                    if (self.broadcast_guard.filter(question) is not None
                            and self.broadcast_guard.filter(answer) is not None):
                        config['msg'].extend([{'role': 'user', 'content': question},
                                              {'role': 'assistant', 'content': answer}])
            if not self.memory['enabled']:
                return config
            self.sessions[sessionid] = config

            while len(self.sessions) > self.MAX_SESSIONS:
                self.sessions.popitem(last=False)

            return self.sessions[sessionid]

    def _trim_session(self, session):
        excess = len(session['msg']) - 2 - self.memory['max_turns'] * 2
        if excess > 0:
            del session['msg'][2:2 + excess]

    @staticmethod
    def _discard_pending_question(session, pending_question):
        """Rollback this generation's object, never another turn with equal text."""
        if session is not None and pending_question is not None:
            session['msg'][:] = [item for item in session['msg'] if item is not pending_question]

    def _save_turn(self, sessionid, question, answer):
        if self.filter_broadcast_text(str(sessionid)) is None or not self._safe_turn(question, answer):
            return False
        if self.memory_store is not None:
            self.memory_store.save_turn(self.character_id, self.channel, sessionid, question, answer)
        return True

    def get_tool_context(self, sessionid):
        """Copy the original persona, facts and bounded history for a tool turn."""
        if self.filter_broadcast_text(str(sessionid)) is None:
            return []
        with self.turn_lock:
            messages = deepcopy(self.get_chat_session(sessionid)['msg'])
            messages[1] = {'role': 'system', 'content': 'current time is:' + self.common.get_bj_time()}
            return messages

    def remember_tool_turn(self, sessionid, question, answer):
        """Save only final text; the tool caller owns cancellation authorization."""
        if not isinstance(question, str) or not isinstance(answer, str) or not answer.strip():
            raise ValueError('工具记忆只能保存有效的最终问答文本。')
        if (self.filter_broadcast_text(str(sessionid)) is None or not self._safe_turn(question, answer)):
            return False
        with self.turn_lock:
            session = self.get_chat_session(sessionid)
            if self._save_turn(sessionid, question, answer) is False:
                return False
            session['msg'].extend([{'role': 'user', 'content': question},
                                   {'role': 'assistant', 'content': answer}])
            self._trim_session(session)
            return True


    def get_sampling_params(self):
        """取当前会话要发的采样参数；配置里没填或已被上游拒绝的项直接跳过。"""
        params = {}
        keys = ('max_tokens',) if self.data_chatgpt.get('minimal_request') else self.SAMPLING_KEYS
        for key in keys:
            if key in self.unsupported_sampling:
                continue
            value = self.data_chatgpt.get(key)
            if value is None or value == "":
                continue
            params[key] = value
        return params

    @_runtime_turn
    def create_completion(self, client, stream=False, **kwargs):
        """带采样参数发起请求，上游拒哪个就去掉哪个重试，不让一个参数把整条直播链路挂掉。"""
        if not self._safe_messages(kwargs.get('messages', [])):
            return None
        params = self.get_sampling_params()
        while True:
            request = dict(kwargs)
            request.update(params)
            if stream:
                request["stream"] = True
            try:
                if not self.reserve_request():
                    return None
                if not self._runtime_request_is_current():
                    return None
                return client.chat.completions.create(**request)
            except openai.BadRequestError as error:
                if not self._runtime_request_is_current():
                    return None
                if (getattr(self, 'runtime_control', None) is not None
                        or not self.data_chatgpt.get('retry_unsupported_params', True)):
                    raise
                # 报文里点名的参数才丢，避免把无关的 400 也吞成重试
                dropped = [key for key in params if key in str(error)]
                if not dropped:
                    raise
                for key in dropped:
                    params.pop(key, None)
                    self.unsupported_sampling.add(key)
                logger.warning(f"上游不接受参数 {dropped}，去掉后重试。")

    @staticmethod
    def _tool_completion_metadata(response, choice, message):
        reason = getattr(choice, 'finish_reason', None)
        reason = reason if reason in ('stop', 'length', 'tool_calls', 'content_filter', 'function_call') else 'unknown'
        usage = getattr(response, 'usage', None)
        counts = {}
        for name in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
            value = getattr(usage, name, None)
            if type(value) is int and value >= 0:
                counts[name] = value
        value = getattr(getattr(usage, 'completion_tokens_details', None), 'reasoning_tokens', None)
        if type(value) is int and value >= 0:
            counts['reasoning_tokens'] = value
        content, reasoning, calls = message.get('content'), message.get('reasoning_content'), message.get('tool_calls')
        return {'finish_reason': reason, 'usage': counts,
                'content_length': len(content) if isinstance(content, str) else 0,
                'reasoning_length': len(reasoning) if isinstance(reasoning, str) else 0,
                'tool_call_count': len(calls) if isinstance(calls, list) else 0}

    def get_tool_completion(self, messages, tools):
        """One bounded native tool turn; the caller owns execution and authorization."""
        self.last_tool_completion = {}
        if not self._safe_messages(messages):
            return None
        keys = self.get_api_keys()
        key = keys[0] if keys else None
        if not key:
            raise ValueError('工具调用缺少本机环境变量或受保护配置中的 API Key。')
        params = self.get_sampling_params()
        tokens = self.data_chatgpt.get('max_tokens', 512)
        if type(tokens) is not int or not 1 <= tokens <= 32768:
            raise ValueError('max_tokens 须为 1–32768 的整数。')
        params['max_tokens'] = tokens
        client = openai.OpenAI(base_url=self.data_openai['api'], api_key=key,
                               timeout=60, max_retries=0)
        try:
            request = dict(model=self.data_chatgpt['model'], messages=messages, stream=False, **params)
            if tools:
                request['tools'] = tools
            response = client.chat.completions.create(**request)
            choice = response.choices[0]
            message = choice.message.model_dump(exclude_none=True)
            self.last_tool_completion = self._tool_completion_metadata(response, choice, message)
            logger.info(f'工具模型响应元数据：{self.last_tool_completion}')
            return message
        finally:
            client.close()

    @_runtime_turn
    def chat_with_gpt(self, messages):
        """
        使用 ChatGPT 接口生成回复消息
        :param messages: 上下文消息列表
        :return: ChatGPT 返回的回复消息
        """
        if not self._safe_messages(messages):
            return None
        keys = self.get_api_keys()
        max_length = len(keys) - 1

        try:
            if not keys or not self.data_chatgpt.get('model'):
                logger.error(f"请设置openai Api Key")
                return None
            else:
                # 判断是否所有 API key 均已达到速率限制
                if self.current_key_index > max_length:
                    self.current_key_index = 0
                    logger.warning(f"全部Key均已达到速率限制,请等待一分钟后再尝试")
                    return None

            logger.debug(f"openai.__version__={openai.__version__}")

            # 判断openai库版本，1.x.x和0.x.x有破坏性更新
            if version.parse(openai.__version__) < version.parse('1.0.0'):
                openai.api_base = self.data_openai['api']
                openai.api_key = keys[self.current_key_index]
                if not self.reserve_request():
                    return None
                if not self._runtime_request_is_current():
                    return None
                # 调用 ChatGPT 接口生成回复消息
                resp = openai.ChatCompletion.create(
                    model=self.data_chatgpt['model'],
                    messages=messages,
                    timeout=30,
                    **self.get_sampling_params()
                )

                resp = resp['choices'][0]['message']['content']
            else:
                client = openai.OpenAI(base_url=self.data_openai['api'], api_key=keys[self.current_key_index],
                                       max_retries=0 if self.data_chatgpt.get('request_limit') or getattr(self, 'runtime_control', None) is not None else 2)
                # 调用 ChatGPT 接口生成回复消息
                try:
                    resp = self.create_completion(client, model=self.data_chatgpt['model'], messages=messages, timeout=30)
                    resp = resp.choices[0].message.content if resp is not None else None
                finally:
                    client.close()
        # 处理 OpenAIError 异常
        except openai.OpenAIError as e:
            if not self._runtime_request_is_current():
                return None
            if (getattr(self, 'runtime_control', None) is None
                    and str(e).__contains__("Rate limit reached for default-gpt-3.5-turbo")
                    and self.current_key_index <= max_length):
                self.current_key_index = self.current_key_index + 1
                logger.warning("速率限制，尝试切换key")
                msg = self.chat_with_gpt(messages)
                return msg
            elif (getattr(self, 'runtime_control', None) is None and str(e).__contains__(
                    "Your access was terminated due to violation of our policies") and self.current_key_index <= max_length):
                logger.warning('当前 Key 的访问被阻止，请检查本机凭据。')

                # 判断是否所有 API key 均已尝试
                if self.current_key_index + 1 > max_length:
                    return None
                else:
                    logger.warning("访问被阻止，尝试切换Key")
                    self.current_key_index = self.current_key_index + 1
                    msg = self.chat_with_gpt(messages)
                    return msg
            else:
                logger.error(f'兼容接口调用失败：{type(e).__name__}，HTTP {getattr(e, "status_code", "unknown")}')
                return None

        return resp

    @_runtime_turn
    def chat_stream(self, msg, sessionid):
        """
        ChatGPT 流式对话函数
        :param msg: 用户输入的消息
        :param sessionid: 当前会话 ID
        :return: resp - 响应消息
        """
        session = pending_question = None
        handed_off = False
        try:
            if (self.filter_broadcast_text(msg) is None
                    or self.filter_broadcast_text(str(sessionid)) is None):
                return None
            # 获取当前会话
            session = self.get_chat_session(sessionid)

            # 将用户输入的消息添加到会话中
            pending_question = {"role": "user", "content": msg}
            session['msg'].append(pending_question)

            # 添加当前时间到会话中
            session['msg'][1] = {"role": "system", "content": "current time is:" + self.common.get_bj_time()}

            # logger.warning(sessionid)
            # logger.warning(session)

            messages = session['msg']

            keys = self.get_api_keys()
            max_length = len(keys) - 1

            if not keys or not self.data_chatgpt.get('model'):
                logger.error(f"请设置openai Api Key")
                return None
            else:
                # 判断是否所有 API key 均已达到速率限制
                if self.current_key_index > max_length:
                    self.current_key_index = 0
                    logger.warning(f"全部Key均已达到速率限制,请等待一分钟后再尝试")
                    return None

            logger.debug(f"openai.__version__={openai.__version__}")

            # 判断openai库版本，1.x.x和0.x.x有破坏性更新
            if version.parse(openai.__version__) < version.parse('1.0.0'):
                openai.api_base = self.data_openai['api']
                openai.api_key = keys[self.current_key_index]
                # 调用 ChatGPT 接口生成回复消息
                resp = openai.ChatCompletion.create(
                    model=self.data_chatgpt['model'],
                    messages=messages,
                    timeout=30,
                    stream=True,
                    **self.get_sampling_params()
                )

            else:
                client = openai.OpenAI(base_url=self.data_openai['api'], api_key=keys[self.current_key_index],
                                       max_retries=0 if self.data_chatgpt.get('request_limit') or getattr(self, 'runtime_control', None) is not None else 2)
                # 调用 ChatGPT 接口生成回复消息
                resp = self.create_completion(
                    client,
                    stream=True,
                    model=self.data_chatgpt['model'],
                    messages=messages,
                    timeout=30
                )

            # No chunk is public until the complete text has passed the same rule set.
            try:
                chunks = list(resp) if resp is not None else []
            finally:
                if version.parse(openai.__version__) >= version.parse('1.0.0'):
                    client.close()
            parts = []
            for chunk in chunks:
                choices = chunk.get('choices', []) if isinstance(chunk, dict) else getattr(chunk, 'choices', [])
                if not choices:
                    continue
                delta = choices[0].get('delta', {}) if isinstance(choices[0], dict) else choices[0].delta
                content = delta.get('content') if isinstance(delta, dict) else getattr(delta, 'content', None)
                if isinstance(content, str):
                    parts.append(content)
            if (not self._runtime_request_is_current()
                    or self.filter_broadcast_text(''.join(parts)) is None):
                return None
            handed_off = True  # The original streaming caller commits the final answer.
            return iter(chunks)

        except Exception as e:
            logger.error(f'流式对话处理失败：{type(e).__name__}')
            return None
        finally:
            if not handed_off:
                self._discard_pending_question(session, pending_question)


    # 调用gpt接口，获取返回内容
    def get_gpt_resp(self, username, prompt, stream=False, should_yield=None):
        self.reset_broadcast_blocked()
        previous = getattr(self._runtime_context, 'should_yield', _UNSET_EPOCH)
        self._runtime_context.should_yield = should_yield
        try:
            if not stream:
                # 调用 ChatGPT 接口生成回复消息
                resp_content = self.chat(prompt, username)
            else:
                resp_content = self.chat_stream(prompt, username)

            return resp_content
        except Exception as e:
            logger.error(f'对话调用失败：{type(e).__name__}')
            return None
        finally:
            if previous is _UNSET_EPOCH:
                self._runtime_context.__dict__.pop('should_yield', None)
            else:
                self._runtime_context.should_yield = previous
    
    # 添加AI返回消息到会话，用于提供上下文记忆
    def add_assistant_msg_to_session(self, username, message):
        session = pending_question = None
        committed = False
        try:
            if (self.filter_broadcast_text(str(username)) is None
                    or self.filter_broadcast_text(message) is None):
                session = self.sessions.get(str(username))
                if session and len(session['msg']) > 2 and session['msg'][-1].get('role') == 'user':
                    pending_question = session['msg'][-1]
                return {"ret": False}
            # 获取当前用户的会话
            session = self.get_chat_session(str(username))
            if len(session['msg']) >= 3 and session['msg'][-1]['role'] == 'user':
                pending_question = session['msg'][-1]
                if self._save_turn(str(username), pending_question['content'], message) is False:
                    return {"ret": False}
            # 将 ChatGPT 返回的回复消息添加到会话中
            session['msg'].append({"role": "assistant", "content": message})
            committed = True
            self._trim_session(session)

            # logger.warning(str(username))
            # logger.warning(session)

            return {"ret": True}
        except Exception as e:
            logger.error(f'对话记忆保存失败：{type(e).__name__}')
            return {"ret": False}
        finally:
            if not committed:
                self._discard_pending_question(session, pending_question)

