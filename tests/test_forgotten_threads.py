#!/usr/bin/env python3
# ruff: noqa: CPY001
"""scripts/forgotten_threads.py (放置された会話を出すお試し) のテスト. claude の呼び出しは差し替える."""

from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import timezone
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
import forgotten_threads as ft  # noqa: E402

NOW = datetime.now(timezone.utc)


def _row(kind: str, text: str, days: float, **extra: object) -> dict:
    ts = (NOW - timedelta(days=days)).isoformat().replace('+00:00', 'Z')
    content = [{'type': 'text', 'text': text}]
    return {'type': kind, 'timestamp': ts, 'cwd': '/w/my app', 'message': {'content': content}, **extra}


def _write(config: Path, sid: str, rows: list[dict]) -> None:
    path = config / 'projects' / '-w-app' / f'{sid}.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('壊れた行\n' + '\n'.join(json.dumps(r, ensure_ascii=False) for r in rows), encoding='utf-8')


def _ids(config: Path, closed: dict[str, str] | None = None) -> list[str]:
    return [t.id for t in ft.collect([config], NOW, 2, 30, closed or {})]


@pytest.mark.parametrize(
    ('rows', 'picked'),
    [
        ([_row('user', '認証を直して', 3), _row('assistant', 'A と B どちら？', 3)], True),
        ([_row('user', '認証を直して', 1)], False),
        ([_row('user', '認証を直して', 40)], False),
        # 自動通知が今日届いていても、人間が触っていなければ放置
        ([_row('user', 'ログも見て', 3), _row('user', '[REPORT project=a worker=1] 完了', 0)], True),
        # /clear で別の会話に引き継いだ
        ([_row('user', 'ログも見て', 3), _row('user', '[BRIEF-REQUEST dispatcher reason=x] 区切ります', 3)], False),
        ([_row('user', '[squad-web 指示] ログも見て', 3)], True),
        ([_row('user', '/q/projects/a/tasks/worker2.yaml を確認してください', 3)], False),
        ([_row('user', '要約して', 3, entrypoint='sdk-cli')], False),
        ([_row('user', '<command-name>/clear</command-name>', 3)], False),
    ],
)
def test_collect(tmp_path: Path, rows: list[dict], picked: bool) -> None:
    _write(tmp_path, 'aaaa', rows)
    assert _ids(tmp_path) == (['aaaa'] if picked else [])


def test_closed_thread_returns_only_after_human_resumes(tmp_path: Path) -> None:
    _write(tmp_path, 'aaaa', [_row('user', '認証を直して', 5)])
    assert _ids(tmp_path, {'aaaa': (NOW - timedelta(days=4)).isoformat()}) == []
    assert _ids(tmp_path, {'aaaa': (NOW - timedelta(days=6)).isoformat()}) == ['aaaa']


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(ft, 'CLOSED_PATH', tmp_path / 'state' / 'closed.json')
    monkeypatch.setattr(ft, 'config_dirs', lambda extra: [tmp_path])
    for n in range(4):
        _write(tmp_path, f'{n}000', [_row('user', '認証を直して', 3 + n)])
    return tmp_path


def _fake_claude(monkeypatch: pytest.MonkeyPatch, stdout: str) -> None:
    result = subprocess.CompletedProcess([], 0, stdout, '')
    monkeypatch.setattr(ft.subprocess, 'run', lambda *a, **k: result)


def test_shows_at_most_three_and_close_hides(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    items = [{'id': i, 'topic': '認証', 'stuck': '返事待ち'} for i in ('0000', '1000', '2000', '3000', 'unknown')]
    _fake_claude(monkeypatch, json.dumps({'structured_output': {'forgotten': items}}))
    assert ft.main([]) == 0
    out = capsys.readouterr().out
    assert out.count('■') == 3
    assert 'ほか 1 件' in out
    assert f"cd '/w/my app' && CLAUDE_CONFIG_DIR={home} claude --resume 0000" in out
    assert ft.main(['--close', '0']) == 0
    assert '0000' not in [t.id for t in ft.collect([home], NOW, 2, 30, ft.load_closed())]


def test_judge_failure_is_not_reported_as_nothing_forgotten(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    _fake_claude(monkeypatch, 'Not logged in')
    assert ft.main([]) == 1
    captured = capsys.readouterr()
    assert 'Not logged in' in captured.err
    assert 'ありません' not in captured.out
