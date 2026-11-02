import json
from utils.stage_settings import public_settings


def test_stage_settings_expose_only_safe_display_fields(tmp_path):
    path = tmp_path / "private.json"
    path.write_text(json.dumps({"openai": {"api_key": ["NEVER_EXPOSE"]}, "stage": {"cast": "pet", "announcement": "欢迎 <b>观众</b>", "reactions": False}}))
    result = public_settings(path)
    assert result == {"cast": "pet", "announcement": "欢迎 <b>观众</b>", "reactions": False}
    assert "NEVER_EXPOSE" not in json.dumps(result)


def test_invalid_cast_and_oversized_notice_are_bounded(tmp_path):
    path = tmp_path / "private.json"
    path.write_text(json.dumps({"stage": {"cast": "../../secret", "announcement": "鲸" * 1000}}))
    result = public_settings(path)
    assert result["cast"] == "both"
    assert len(result["announcement"]) == 120
    assert result["reactions"] is True
