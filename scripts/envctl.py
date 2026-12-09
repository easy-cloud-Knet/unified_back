#!/usr/bin/env python3
"""배포 환경 변수 도구. 목록은 deploy/env.toml (단일 원천), 값은 GitHub Environment secrets / variables.

  envctl.py render  --out .env      GitHub secrets·vars(JSON) → .env. 필수 값이 없으면 이름만 출력하고 실패
  envctl.py report  --env NAME      어떤 값이 설정됐는지 표 (Markdown, 값은 숨김) → Actions Job Summary
  envctl.py example                 .env.example 생성
  envctl.py list                    목록 표 (이름·종류·필수·설명)

render/report 는 환경 변수 SECRETS_JSON, VARS_JSON 을 읽는다 (워크플로가 toJSON(secrets), toJSON(vars) 로 넣음).
표준 라이브러리만 쓴다 (Python 3.11+, tomllib).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "deploy" / "env.toml"
GITHUB_BUILTIN = {"GITHUB_TOKEN"}


@dataclass(frozen=True)
class EnvEntry:
    name: str
    kind: str                 # secret | var
    required: bool
    description: str
    default: str | None = None
    example: str | None = None
    scope: str = "app"        # app | compose
    section: str = ""

    @property
    def store(self) -> str:
        return "Environment secrets" if self.kind == "secret" else "Environment variables"


@dataclass
class RenderResult:
    written: list[str]
    missing: list[str]
    wrong_kind: list[str]


class Manifest:
    def __init__(self, entries: list[EnvEntry], sections: dict[str, str]):
        self.entries = entries
        self._by_name = {e.name: e for e in entries}
        self._sections = sections

    # ------------------------------------------------------------ 로드
    @classmethod
    def load(cls, path: Path = DEFAULT_MANIFEST) -> "Manifest":
        text = path.read_text(encoding="utf-8")
        data = tomllib.loads(text)
        sections, current = {}, ""
        for line in text.splitlines():           # 주석 구분선을 .env.example 섹션 제목으로 쓴다
            if line.startswith("# ----"):
                current = line.strip("# -").strip()
            elif line.startswith("[") and line.endswith("]"):
                sections[line[1:-1]] = current
        entries = [EnvEntry(name=name, kind=v["kind"], required=bool(v.get("required", False)),
                            description=v.get("description", ""), default=v.get("default"),
                            example=v.get("example"), scope=v.get("scope", "app"), section=sections.get(name, ""))
                   for name, v in data.items()]
        return cls(entries, sections)

    @property
    def names(self) -> set[str]:
        return set(self._by_name)

    def required_names(self, kind: str) -> list[str]:
        return [e.name for e in self.entries if e.required and e.kind == kind]

    # ------------------------------------------------------------ 값 찾기
    @staticmethod
    def _lookup(entry: EnvEntry, secrets: dict, vars_: dict) -> tuple[str | None, bool]:
        """(값, 다른 저장소에서 찾았는지). 빈 문자열은 없는 것으로 본다."""
        own, other = (secrets, vars_) if entry.kind == "secret" else (vars_, secrets)
        if own.get(entry.name):
            return str(own[entry.name]), False
        if other.get(entry.name):
            return str(other[entry.name]), True
        return None, False

    # ------------------------------------------------------------ render
    def render(self, secrets: dict, vars_: dict, out: Path) -> RenderResult:
        lines, written, missing, wrong = [], [], [], []
        for e in self.entries:
            value, misplaced = self._lookup(e, secrets, vars_)
            if misplaced:
                wrong.append(e.name)
                if e.kind == "secret":
                    value = None      # 비밀 값이 공개 Variables 에 있으면 쓰지 않는다 (옮기도록 실패시킴)
            if value is None:
                if e.required:
                    missing.append(e.name)
                continue
            if "\n" in value or "\r" in value:
                raise ValueError(f"{e.name}: multi-line values are not supported")
            lines.append(f"{e.name}={value}")
            written.append(e.name)
        result = RenderResult(written, sorted(missing), sorted(wrong))
        if not result.missing:
            fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            os.chmod(out, 0o600)
        return result

    # ------------------------------------------------------------ report
    def status(self, entry: EnvEntry, secrets: dict, vars_: dict) -> str:
        value, misplaced = self._lookup(entry, secrets, vars_)
        if misplaced:
            where = "Variables" if entry.kind == "secret" else "Secrets"
            return f"⚠️ {where} 에 있음 ({entry.store} 로 옮기기)"
        if value is not None:
            return "✅ 설정됨" if entry.kind == "secret" else f"✅ {value}"
        if entry.required:
            return "❌ 없음"
        return f"➖ 기본값 {entry.default}" if entry.default else "➖ 비어 있음"

    def blocking(self, secrets: dict, vars_: dict) -> list[str]:
        """배포를 막는 값: 필수인데 없거나, 필수 secret 이 공개 Variables 에 있음 (render 가 실패하는 경우와 같음)."""
        out = []
        for e in self.entries:
            if not e.required:
                continue
            value, misplaced = self._lookup(e, secrets, vars_)
            if value is None or (misplaced and e.kind == "secret"):
                out.append(e.name)
        return sorted(out)

    def report(self, env_name: str, secrets: dict, vars_: dict) -> str:
        rows = [(e, self.status(e, secrets, vars_)) for e in self.entries]
        missing = self.blocking(secrets, vars_)
        warn = [e.name for e, s in rows if s.startswith("⚠️")]
        extra = sorted((set(secrets) | set(vars_)) - self.names - GITHUB_BUILTIN)
        out = [f"## 환경 변수: `{env_name}`", ""]
        verdict = "✅ 배포 가능" if not missing else f"❌ 배포 불가, 필수 값 {len(missing)}개 확인 필요: " + ", ".join(
            f"`{m}`" for m in missing)
        out += [verdict, ""]
        if warn:
            out += ["⚠️ 저장 위치가 틀린 값: " + ", ".join(f"`{w}`" for w in warn), ""]
        out += ["| 이름 | 종류 | 필수 | 상태 | 설명 |", "|---|---|---|---|---|"]
        for e, s in rows:
            out.append(f"| `{e.name}` | {e.kind} | {'필수' if e.required else '선택'} | {s} | {e.description} |")
        if extra:
            out += ["", "### 목록(deploy/env.toml)에 없는 값", "", "배포에 쓰이지 않습니다. 필요 없으면 지우고, 필요하면 목록에 추가하세요.", ""]
            out += [f"- `{x}` ({'secret' if x in secrets else 'var'})" for x in extra]
        return "\n".join(out) + "\n"

    # ------------------------------------------------------------ example / list
    def example(self) -> str:
        out = ["# 자동 생성: uv run scripts/envctl.py example > .env.example  (원천: deploy/env.toml)",
               "# 운영 값은 GitHub Environment secrets / variables 에 넣는다 (docs/08-deployment.md 3.2).", ""]
        section = None
        for e in self.entries:
            if e.section != section:
                section = e.section
                out += ["", f"# ---- {section} ----"] if len(out) > 3 else [f"# ---- {section} ----"]
            tag = f"[{e.kind}{', 필수' if e.required else ''}]"
            out.append(f"# {e.description} {tag}")
            value = e.example if e.required else (e.default or "")
            out.append(f"{e.name}={value}" if e.required else f"# {e.name}={value}")
        return "\n".join(out) + "\n"

    def table(self) -> str:
        out = ["| 이름 | 종류 | 필수 | 기본값 | 설명 |", "|---|---|---|---|---|"]
        for e in self.entries:
            out.append(f"| `{e.name}` | {e.kind} | {'필수' if e.required else '선택'} | "
                       f"{'' if e.default is None else e.default} | {e.description} |")
        return "\n".join(out) + "\n"


def _json_env(name: str) -> dict:
    raw = os.environ.get(name) or "{}"
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render")
    r.add_argument("--out", type=Path, default=Path(".env"))
    rep = sub.add_parser("report")
    rep.add_argument("--env", default="?")
    rep.add_argument("--strict", action="store_true", help="필수 값이 없으면 실패")
    sub.add_parser("example")
    sub.add_parser("list")
    args = p.parse_args(argv)
    m = Manifest.load(args.manifest)

    if args.cmd == "example":
        sys.stdout.write(m.example())
        return 0
    if args.cmd == "list":
        sys.stdout.write(m.table())
        return 0
    secrets, vars_ = _json_env("SECRETS_JSON"), _json_env("VARS_JSON")
    if args.cmd == "report":
        text = m.report(args.env, secrets, vars_)
        sys.stdout.write(text)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as f:
                f.write(text)
        return 1 if (args.strict and m.blocking(secrets, vars_)) else 0
    result = m.render(secrets, vars_, args.out)
    for name in result.wrong_kind:
        print(f"::warning::{name} is stored in the wrong place (see deploy/env.toml kind)")
    if result.missing:
        print("::error::missing required environment values: " + ", ".join(result.missing))
        return 1
    print(f"wrote {len(result.written)} values to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
