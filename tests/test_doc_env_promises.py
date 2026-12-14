"""Contract: every ``STAGEFORGE_*`` env var the docs promise must exist in code.

The 2026-12-14 audit found ``STAGEFORGE_CONFIG`` / ``STAGEFORGE_LOG_LEVEL``
/ ``STAGEFORGE_FAKE_INPUT`` documented since the beginning but read by no
code — "documentation as an unchecked promise". This test makes that whole
class of bug impossible to reintroduce silently: scan the operator-facing
docs for env-var names, require each to appear somewhere in ``src/`` or
``godot/`` (the Godot-side vars live in the receiver scripts).
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_DOC_FILES = ("docs/09-configuration.md", "docs/10-development.md")
_CODE_DIRS = ("src", "godot")
_ENV_VAR = re.compile(r"\bSTAGEFORGE_[A-Z0-9_]+\b")


def test_promised_env_vars_exist_in_code() -> None:
    promised: set[str] = set()
    for doc in _DOC_FILES:
        promised.update(_ENV_VAR.findall((_ROOT / doc).read_text(encoding="utf-8")))
    assert promised, "no STAGEFORGE_* vars promised in the docs — scan broken?"

    code = ""
    for directory in _CODE_DIRS:
        for path in (_ROOT / directory).rglob("*"):
            if path.suffix in {".py", ".gd", ".yml", ".yaml", ".toml"}:
                code += path.read_text(encoding="utf-8", errors="replace")

    missing = sorted(name for name in promised if name not in code)
    assert not missing, (
        f"docs promise env vars no code reads: {missing} — either implement "
        "them or remove the promise (the audit found exactly this class of "
        "drift with STAGEFORGE_CONFIG/LOG_LEVEL/FAKE_INPUT)"
    )


def test_code_env_vars_are_documented() -> None:
    """Reverse direction: every ``STAGEFORGE_*`` the code reads is promised somewhere in docs.

    Cheaper than the forward test to violate, harder to notice: an
    undocumented env var is an operator trap (it works, but nobody can
    discover it). Godot-side vars count their own READMEs as docs.
    """
    code_vars: set[str] = set()
    for directory in ("src", "godot"):
        for path in (_ROOT / directory).rglob("*"):
            if path.suffix in {".py", ".gd"}:
                code_vars.update(
                    _ENV_VAR.findall(path.read_text(encoding="utf-8", errors="replace"))
                )
    assert code_vars, "no STAGEFORGE_* vars found in code — scan broken?"

    docs = ""
    for doc in (_ROOT / "docs").rglob("*.md"):
        docs += doc.read_text(encoding="utf-8", errors="replace")
    for readme in (_ROOT / "godot").rglob("*.md"):
        docs += readme.read_text(encoding="utf-8", errors="replace")

    undocumented = sorted(name for name in code_vars if name not in docs)
    assert not undocumented, (
        f"code reads env vars no doc mentions: {undocumented} — document "
        "them (docs/09 env table or godot/README) or drop the code"
    )
