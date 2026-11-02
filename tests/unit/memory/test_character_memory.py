"""Role/channel isolation, restart recovery and local replies use no network."""
from utils.gpt_model import chatgpt as module
from utils.runtime_store import RuntimeStore


def adapter(role='main', channel='live', **memory):
    return module.Chatgpt({}, {'preset': f'你是{role}', 'character_id': role,
        'channel': channel, 'memory': {'enabled': True, 'persist': True,
                                     'max_turns': 2, **memory}})


def test_instances_do_not_share_personality_or_history(monkeypatch):
    monkeypatch.setattr(module, 'get_store', lambda: None, raising=False)
    main, pet = adapter(), adapter('pet')
    main.chat_with_gpt = lambda messages: '大肥鱼的回答'
    main.chat('只告诉大肥鱼的事', '同一个人')
    assert pet.get_chat_session('同一个人')['msg'][0]['content'] == '你是pet'
    assert all('只告诉大肥鱼' not in m['content'] for m in pet.get_chat_session('同一个人')['msg'])


def test_restart_restores_only_matching_role_channel_and_user(monkeypatch, tmp_path):
    store = RuntimeStore(tmp_path / 'events.db', tmp_path)
    monkeypatch.setattr(module, 'get_store', lambda: store, raising=False)
    main = adapter()
    main.chat_with_gpt = lambda messages: '这是旧回复'
    main.chat('这是旧问题', '用户甲')
    restored = adapter().get_chat_session('用户甲')['msg']
    assert restored[-2:] == [{'role': 'user', 'content': '这是旧问题'},
                             {'role': 'assistant', 'content': '这是旧回复'}]
    for other, user in [(adapter('pet'), '用户甲'), (adapter(channel='qq:app1'), '用户甲'),
                        (adapter(), '用户乙')]:
        assert len(other.get_chat_session(user)['msg']) == 2


def test_short_context_is_bounded_but_archive_is_not_deleted(monkeypatch, tmp_path):
    store = RuntimeStore(tmp_path / 'events.db', tmp_path)
    monkeypatch.setattr(module, 'get_store', lambda: store, raising=False)
    main = adapter()
    main.chat_with_gpt = lambda messages: '回复'
    for n in range(5):
        main.chat(f'问题{n}', '用户')
    assert len(main.get_chat_session('用户')['msg']) == 6  # two system + two turns
    restored = adapter().get_chat_session('用户')['msg']
    assert [m['content'] for m in restored if m['role'] == 'user'] == ['问题3', '问题4']
    assert store.fetch_all('SELECT COUNT(*) FROM conversation_turns') == [(5,)]


def test_quick_reply_and_manual_facts_are_role_specific(monkeypatch):
    monkeypatch.setattr(module, 'get_store', lambda: None, raising=False)
    main = adapter(facts='最喜欢的颜色：蓝色', quick_replies={'晚安': '晚安，明天见。'})
    main.chat_with_gpt = lambda messages: (_ for _ in ()).throw(AssertionError('must stay local'))
    assert main.get_gpt_resp('用户', '晚安') == '晚安，明天见。'
    assert '蓝色' in main.get_chat_session('用户')['msg'][0]['content']
    assert '蓝色' not in adapter('pet').get_chat_session('用户')['msg'][0]['content']


def test_failed_reply_and_memory_disabled_do_not_restore_turns(monkeypatch, tmp_path):
    store = RuntimeStore(tmp_path / 'events.db', tmp_path)
    monkeypatch.setattr(module, 'get_store', lambda: store, raising=False)
    main = adapter()
    main.chat_with_gpt = lambda messages: None
    assert main.chat('失败的问题', '用户') is None
    assert len(main.get_chat_session('用户')['msg']) == 2
    main = adapter(enabled=False)
    main.chat_with_gpt = lambda messages: '回复'
    main.chat('不记忆的问题', '用户')
    assert len(main.get_chat_session('用户')['msg']) == 2


def test_sqlite_backup_preserves_records_and_refuses_overwrite(tmp_path):
    import pytest
    store = RuntimeStore(tmp_path / 'events.db', tmp_path)
    store.append('chat', data={'content': '保留的真实数据'})
    target = tmp_path / 'backups/copy.db'
    store.backup(target)
    assert RuntimeStore(target, tmp_path).history('chat') == [{'content': '保留的真实数据'}]
    with pytest.raises(FileExistsError):
        store.backup(target)
