"""07장 3.1 join-info"""
from app.cli import join_info
from tests.conftest import make_settings


def test_join_info_prints_url_and_token(capsys):
    assert join_info(make_settings()) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ["CORE_JOIN_URL=http://10.0.0.2:8001/internal/cores/connect", "CORE_JOIN_TOKEN=join-secret"]


def test_join_info_requires_token(capsys):
    assert join_info(make_settings(core_join_token="")) == 1
    assert "CORE_JOIN_TOKEN" in capsys.readouterr().err
