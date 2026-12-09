"""08장 환경 변수 목록 (deploy/env.toml) 과 scripts/envctl.py"""
import importlib.util
import re
import sys
from pathlib import Path

import pytest

from app.config import Settings

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("envctl", ROOT / "scripts" / "envctl.py")
envctl = importlib.util.module_from_spec(_spec)
sys.modules["envctl"] = envctl
_spec.loader.exec_module(envctl)

COMPOSE_ONLY_LOCAL = {"MYSQL_PORT", "MYSQL_ROOT_PASSWORD", "IMAGE", "TAG"}   # 로컬 프로필·배포 스크립트가 넣음


@pytest.fixture(scope="module")
def manifest():
    return envctl.Manifest.load(ROOT / "deploy" / "env.toml")


def test_manifest_covers_settings(manifest):
    """앱 설정이 하나라도 빠지면 운영에서 기본값으로 조용히 돌게 된다"""
    fields = {k.upper() for k in Settings.model_fields}
    assert fields - manifest.names == set()
    app_entries = {e.name for e in manifest.entries if e.scope == "app"}
    assert app_entries - fields == set()


def test_manifest_covers_compose(manifest):
    used = set(re.findall(r"\$\{([A-Z_]+)", (ROOT / "docker-compose.yml").read_text()))
    assert used - manifest.names - COMPOSE_ONLY_LOCAL == set()


def test_entries_are_valid(manifest):
    for e in manifest.entries:
        assert e.kind in ("secret", "var"), e.name
        assert e.description, e.name
        assert e.required or e.default is not None, f"{e.name}: optional needs default"
        assert not (e.required and e.default is not None), f"{e.name}: required with default"


def test_env_example_matches_manifest(manifest):
    assert (ROOT / ".env.example").read_text() == manifest.example()


def test_render_writes_set_values_and_skips_unset(manifest, tmp_path):
    secrets = {n: f"s-{n}" for n in manifest.required_names("secret")} | {"GITHUB_TOKEN": "gh"}
    vars_ = {n: f"v-{n}" for n in manifest.required_names("var")} | {"SMTP_PORT": "2525"}
    out = tmp_path / ".env"
    result = manifest.render(secrets, vars_, out)
    assert result.missing == []
    text = out.read_text()
    assert "JWT_SECRET=s-JWT_SECRET\n" in text and "SMTP_PORT=2525\n" in text
    assert "TIMEZONE=" not in text                      # 비어 있으면 앱 기본값
    assert "GITHUB_TOKEN" not in text                   # 목록에 없는 값은 쓰지 않는다
    assert oct(out.stat().st_mode & 0o777) == "0o600"


def test_render_reports_missing_and_wrong_kind(manifest, tmp_path):
    secrets = {n: "x" for n in manifest.required_names("secret") if n != "JWT_SECRET"}
    vars_ = {n: "x" for n in manifest.required_names("var")} | {"SENDER_PASSWORD": "oops"}
    secrets.pop("SENDER_PASSWORD")
    result = manifest.render(secrets, vars_, tmp_path / ".env")
    assert result.missing == ["JWT_SECRET", "SENDER_PASSWORD"]
    assert result.wrong_kind == ["SENDER_PASSWORD"]     # 비밀 값이 Variables(공개)에 들어감


def test_render_rejects_multiline(manifest, tmp_path):
    secrets = {n: "x" for n in manifest.required_names("secret")} | {"JWT_SECRET": "a\nb"}
    vars_ = {n: "x" for n in manifest.required_names("var")}
    with pytest.raises(ValueError, match="JWT_SECRET"):
        manifest.render(secrets, vars_, tmp_path / ".env")


def test_report_shows_status_without_values(manifest):
    secrets = {"JWT_SECRET": "top-secret-value", "LEGACY_THING": "x", "GITHUB_TOKEN": "gh"}
    vars_ = {"API_PORT": "25121", "JWT_REFRESH_SECRET": "leak"}
    report = manifest.report("production", secrets, vars_)
    assert "top-secret-value" not in report and "leak" not in report
    assert re.search(r"\| `JWT_SECRET` \| secret \| 필수 \| ✅ 설정됨", report)
    assert re.search(r"\| `API_PORT` \| var \| 필수 \| ✅ 25121", report)       # var 는 값도 보여 준다
    assert re.search(r"\| `DATABASE_BACKEND` \| secret \| 필수 \| ❌ 없음", report)
    assert re.search(r"\| `JWT_REFRESH_SECRET` \| secret \| 필수 \| ⚠️ Variables 에 있음", report)
    assert re.search(r"\| `TIMEZONE` \| var \| 선택 \| ➖ 기본값 Asia/Seoul", report)
    assert "❌ 배포 불가" in report and "`JWT_REFRESH_SECRET`" in report.split("\n")[2]
    assert "`LEGACY_THING`" in report and "GITHUB_TOKEN" not in report       # 목록에 없는 값


def test_report_ok_when_complete(manifest):
    secrets = {n: "x" for n in manifest.required_names("secret")}
    vars_ = {n: "x" for n in manifest.required_names("var")}
    assert "✅ 배포 가능" in manifest.report("dev", secrets, vars_)
    assert manifest.blocking(secrets, vars_) == []
