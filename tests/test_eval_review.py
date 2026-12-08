# ruff: noqa: CPY001
"""scripts/eval_review.py の判定と case 定義を確かめる (#159)."""

from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
from eval_review import assistant_text  # noqa: E402
from eval_review import body_of  # noqa: E402
from eval_review import CASES_DIR  # noqa: E402
from eval_review import found  # noqa: E402


def test_body_of_strips_frontmatter() -> None:
    assert body_of('---\nname: x\n---\n# Body\n') == '# Body\n'
    assert body_of('# No frontmatter\n') == '# No frontmatter\n'


def test_found_needs_every_regex_on_one_line() -> None:
    regexes = json.loads((CASES_DIR / 'cases.json').read_text(encoding='utf-8'))[0]['finding_regex']
    assert found('cursor と検索語を併用すると、ページングで行が欠落する', regexes)
    assert not found('cursor を足した\nページングで行が欠落する', regexes)


def test_assistant_text_reads_stream_json() -> None:
    stream = '\n'.join(
        [
            json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'a'}]}}),
            json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Bash'}]}}),
            'not json',
            json.dumps({'type': 'result', 'total_cost_usd': 0.5}),
        ]
    )
    assert assistant_text(stream) == ('a\n', 0.5)


def test_cases_point_at_existing_files() -> None:
    cases = json.loads((CASES_DIR / 'cases.json').read_text(encoding='utf-8'))
    assert any(c['regression'] for c in cases) and any(not c['regression'] for c in cases)
    for c in cases:
        assert (CASES_DIR / c['patch']).is_file() and (CASES_DIR / c['issue']).is_file()
