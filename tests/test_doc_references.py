# ruff: noqa: CPY001
"""エージェントが読む Markdown が、今の repo に無いものを指していないかを確かめる.

指示書・サブエージェント・skill・docs の中のパスは、コードを変えても追従されずに古くなる。
古い記述はエージェントが無いファイルを探したり、旧手順で動いたりする原因になる。
docs/adr/ は決めた時点の記録なので対象外 (削除済みのファイルを指していてよい)。
"""

from __future__ import annotations

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
AGENT_DOCS = sorted(
    {
        *ROOT.glob('instructions/*.md'),
        *ROOT.glob('.claude/agents/*.md'),
        *ROOT.glob('.claude/skills/**/*.md'),
        *ROOT.glob('docs/*.md'),
        ROOT / 'README.md',
        ROOT / 'config' / 'claude-worker' / 'README.md',
    }
)
# `scripts/x.py` や `{SQUAD_ROOT}/docs/y.md` のような、repo 内のファイルを指すバッククォート
PATH_RE = re.compile(
    r'`(?:\{SQUAD_ROOT\}/|\$SQUAD_ROOT/|\./)?'
    r'((?:scripts|squad|docs|queue/templates|config|tests|instructions|\.claude|bin|dashboards)/[\w./-]*[\w/])`'
)
# 利用者が手元で作るファイル (gitignore 済み)
USER_CREATED = {'.claude/settings.local.json'}
# 今は使わないレイアウト。queue/tasks/ は PJ 分割前、<session>:0.<pane> は window 分割前 (#95)
RETIRED = {
    'queue/tasks/': re.compile(r'(?<!projects/<project>/)(?<![\w>/])queue/tasks/'),
    'tmux の pane 指定': re.compile(r'[\w>-]:0\.(?:\d|<pane>)'),
}


def test_backticked_repo_paths_exist() -> None:
    missing = []
    for doc in AGENT_DOCS:
        for i, line in enumerate(doc.read_text(encoding='utf-8').splitlines(), 1):
            for m in PATH_RE.finditer(line):
                p = m.group(1)
                if p in USER_CREATED or (ROOT / p).exists() or (doc.parent / p).exists():
                    continue
                missing.append(f'{doc.relative_to(ROOT)}:{i}: {p}')
    assert not missing, '無いファイルを指している:\n' + '\n'.join(missing)


def test_no_retired_layouts() -> None:
    hits = []
    for doc in AGENT_DOCS:
        for i, line in enumerate(doc.read_text(encoding='utf-8').splitlines(), 1):
            hits += [f'{doc.relative_to(ROOT)}:{i}: {name}' for name, rx in RETIRED.items() if rx.search(line)]
    assert not hits, '今は使わないレイアウト:\n' + '\n'.join(hits)


def test_components_lists_every_instruction_and_agent() -> None:
    """docs/components.md の構成表に、起動時に渡す指示書とサブエージェントが全部載っている."""
    text = (ROOT / 'docs' / 'components.md').read_text(encoding='utf-8')
    names = [p.name for p in (*ROOT.glob('instructions/*.md'), *ROOT.glob('.claude/agents/*.md'))]
    assert not [n for n in names if n not in text]


def test_skill_tables_name_skills_workers_can_load() -> None:
    """指示書の Skill 表に載せた名前が repo の .claude/skills にある.

    トークンありの起動では worker の CLAUDE_CONFIG_DIR を分けるので ~/.claude の skill は見えない (ADR 0010)。
    どの起動でも見えるのは --add-dir で渡す squad repo の .claude/skills だけ。
    """
    have = {p.parent.name for p in ROOT.glob('.claude/skills/*/SKILL.md')}
    missing = []
    for doc in ROOT.glob('instructions/*.md'):
        for i, line in enumerate(doc.read_text(encoding='utf-8').splitlines(), 1):
            missing += [f'{doc.name}:{i}: /{n}' for n in re.findall(r'^\| /([\w-]+)', line) if n not in have]
    assert not missing, 'worker から見えない skill:\n' + '\n'.join(missing)
