import json

import pytest

from utils.game_knowledge import probably_stolen_skill
from utils.game_agent import GameAgent


def test_runtime_game_skill_loads_authored_guidance_not_codex_files():
    skill=probably_stolen_skill()
    assert skill and skill['version']=='1.0-REV12'
    assert '谈判台面' in skill['guidance'] and 'wiki_search' in skill['guidance']
    assert '不能替代当前版本的新观察' in skill['guidance']
    assert 'http' not in skill['guidance']  # Source metadata is not a model instruction.


@pytest.mark.parametrize('value', [{}, {'schema_version':1,'app_id':1,'guidance':['x']},
    {'schema_version':1,'app_id':4348910,'guidance':['x'*1001]},
    {'schema_version':1,'app_id':4348910,'guidance':[{'file':'arbitrary'}]}])
def test_malformed_skill_never_supplies_model_instructions(tmp_path,value):
    p=tmp_path/'skill.json';p.write_text(json.dumps(value))
    assert probably_stolen_skill(p) is None


def test_explicit_quiet_decision_is_not_an_error_or_a_spoken_marker():
    game=GameAgent({'enable':True},lambda *_:{'role':'assistant','content':'<silent/>'})
    game.control('resume');reply=game.respond('自主游戏','继续观察')
    assert reply.text=='' and reply.speak is False
    assert not any(e['event']=='turn_failed' for e in game.status()['events'])


def test_final_round_withholds_tools_and_keeps_a_natural_result():
    received=[]
    def model(messages, tools):
        received.append(tools)
        if not tools:return {'role':'assistant','content':'这扇门还没开，换个角度看看。'}
        return {'role':'assistant','tool_calls':[{'id':str(len(received)),'type':'function',
            'function':{'name':'game_observe','arguments':'{}'}}]}
    game=GameAgent({'enable':True},model);game.control('resume')
    assert game.respond('自主游戏','观察').text=='这扇门还没开，换个角度看看。'
    assert len(received)==5 and received[-1]==[]
