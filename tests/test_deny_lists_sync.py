# ruff: noqa: CPY001
"""watchd の承認保留リストと worker settings の deny が同じ操作を止めることを確かめる.

docs/adr/0010-worker-own-claude-config-dir.md の Decision 6 と Consequences:
bypassPermissions の worker では watchd の保留 (APPROVAL_DENY_DEFAULT, ADR 0006) が働かないので、
同じ操作を config/claude-worker/settings.base.json の deny に書く。二重管理なので、片方だけ変えると落ちる。
"""

from __future__ import annotations

from fnmatch import fnmatchcase
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'squad'))

from watchd import APPROVAL_DENY_DEFAULT  # noqa: E402

SETTINGS = ROOT / 'config' / 'claude-worker' / 'settings.base.json'
# 秘密情報の読み出しを止める deny。watchd の保留とは目的が違うので突き合わせない
SECRET_PREFIXES = ('cat ', 'printenv', 'env')
DANGEROUS = (
    'rm -rf build',
    'rm -r build',
    'rm -fr build',
    'rm -f -r build',
    'rm -Rf build',
    'git push --force origin b',
    'git push origin b -f',
    'git push -f origin b',
    'git reset --hard HEAD~1',
    'git clean -fd',
    'gh pr merge 12',
    'gh pr close 12',
    'gh repo delete o/r',
    'gh release delete v1',
    'mkfs.ext4 /dev/sdz',
    'dd if=/dev/zero of=x',
    'git stash pop',
    'git stash apply stash@{1}',
)
# ADR 0010 の Consequences: psql などの中で打たれるので deny では拾えない、と明記された穴
KNOWN_HOLES = ('psql -c "drop table t"',)


def _bash_denies() -> list[str]:
    deny = json.loads(SETTINGS.read_text())['permissions']['deny']
    pats = [d[len('Bash(') : -1] for d in deny if d.startswith('Bash(')]
    return [p for p in pats if not p.startswith(SECRET_PREFIXES)]


def _denied(cmd: str) -> bool:
    return any(fnmatchcase(cmd, p) for p in _bash_denies())


def test_every_dangerous_command_is_held_and_denied() -> None:
    for cmd in DANGEROUS:
        assert re.search(APPROVAL_DENY_DEFAULT, cmd, re.IGNORECASE), f'watchd が保留しない: {cmd}'
        assert _denied(cmd), f'settings.base.json の deny に無い: {cmd}'


def test_every_deny_pattern_has_a_held_example() -> None:
    """Deny を足したら、その例を DANGEROUS に足し、watchd 側にも同じ操作を足す."""
    for pat in _bash_denies():
        examples = [c for c in DANGEROUS if fnmatchcase(c, pat)]
        assert examples, f'deny {pat!r} に当たる例が DANGEROUS に無い'


def test_known_hole_is_only_in_watchd() -> None:
    for cmd in KNOWN_HOLES:
        assert re.search(APPROVAL_DENY_DEFAULT, cmd, re.IGNORECASE)
        assert not _denied(cmd)
