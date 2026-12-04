#!/usr/bin/env python3
# ruff: noqa: CPY001
"""scripts.bench_report のテスト (#59). fixture の jsonl と queue から作った探索グラフで集計を確かめる."""

from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'squad'))
import bench_report  # noqa: E402
import graph  # noqa: E402


def _rec(task_id: str, config: str, trial: int, **kw: object) -> dict:
    return {
        'task_id': task_id,
        'project': 'pj',
        'status': 'completed',
        'verify_status': 'pass',
        'output_tokens': 100,
        'wall_clock_sec': 60.0,
        'bench': {'suite': 's', 'config': config, 'trial': trial},
        **kw,
    }


def _cell(lines: list[str], header: str, row: int = 2) -> str:
    """Render の出力から、ヘッダ名で指定した列のセルを返す (列位置に依存しない)."""
    cols = [c.strip() for c in lines[0].strip('|').split('|')]
    return lines[row].strip('|').split('|')[cols.index(header)].strip()


def _write_jsonl(path: Path, records: list[dict]) -> Path:
    path.write_text(''.join(json.dumps(r) + '\n' for r in records) + 'not json\n', encoding='utf-8')
    return path


def _report(path: Path, task_id: str, report_id: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'task_id: {task_id}\nreport_id: "{report_id}"\nstatus: completed\n', encoding='utf-8')


def test_groups_by_suite_and_config_and_uses_last_measurement(tmp_path: Path) -> None:
    metrics = _write_jsonl(
        tmp_path / 'm.jsonl',
        [
            {'task_id': 'OLD', 'project': 'pj', 'status': 'completed'},  # bench 無しは集計しない
            _rec('A1', 'sonnet', 1, verify_status='fail'),
            _rec('A1', 'sonnet', 1, output_tokens=300),  # 測り直し: こちらを使う
            _rec('A2', 'sonnet', 2, output_tokens=500, wall_clock_sec=None),
            _rec('B1', 'qwen', 1, status='blocked'),
        ],
    )
    lines = bench_report.render(bench_report.load_bench_records(metrics), None)

    assert lines[2:] == [
        '| s | qwen | 1 | 0/1 | - | 100 | - | - | 60 | - | - | - | - |',
        '| s | sonnet | 2 | 2/2 | - | 400 | - | - | 60 | - | - | - | - |',  # token 1 種のみ: 幅は unknown
    ]


def test_duplicate_work_counts_tasks_with_two_or_more_reports(tmp_path: Path) -> None:
    queue = tmp_path / 'queue'
    reports = queue / 'projects' / 'pj' / 'reports'
    for task_id in ('A1', 'A2'):
        tasks = queue / 'projects' / 'pj' / 'tasks'
        tasks.mkdir(parents=True, exist_ok=True)
        (tasks / f'{task_id}.yaml').write_text(f'task_id: {task_id}\n', encoding='utf-8')
    _report(reports / 'worker1_report.yaml', 'A1', '11111111-1111-4111-8111-111111111111')
    _report(reports / 'archive' / 'worker1_report_A1.yaml', 'A1', '22222222-2222-4222-8222-222222222222')
    _report(reports / 'worker2_report.yaml', 'A2', '33333333-3333-4333-8333-333333333333')
    # cross-review の report は重複に数えない
    _report(reports / 'worker4_review_report.yaml', 'A2', '44444444-4444-4444-8444-444444444444')
    db = tmp_path / 'graph.db'
    graph.sync(queue, db)
    metrics = _write_jsonl(tmp_path / 'm.jsonl', [_rec('A1', 'sonnet', 1), _rec('A2', 'sonnet', 2)])

    assert bench_report.main(['--metrics', str(metrics), '--graph-db', str(db)]) == 0
    records = bench_report.load_bench_records(metrics)
    lines = bench_report.render(records, bench_report.result_counts(db, records))
    assert _cell(lines, '重複作業') == '1/2'


def test_missing_graph_db_shows_dash_and_no_bench_records_fails(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    metrics = _write_jsonl(tmp_path / 'm.jsonl', [_rec('A1', 'sonnet', 1)])
    assert bench_report.main(['--metrics', str(metrics), '--graph-db', str(tmp_path / 'none.db')]) == 0
    out = capsys.readouterr()
    assert _cell(out.out.strip().splitlines(), '重複作業') == '-'
    assert 'squad graph sync' in out.err

    empty = _write_jsonl(tmp_path / 'e.jsonl', [{'task_id': 'OLD', 'project': 'pj'}])
    assert bench_report.main(['--metrics', str(empty)]) == 1


def test_same_trial_label_on_another_task_is_counted_once(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    metrics = _write_jsonl(tmp_path / 'm.jsonl', [_rec('A1', 'sonnet', 1), _rec('A9', 'sonnet', 1)])
    records = bench_report.load_bench_records(metrics)

    assert [r['task_id'] for r in records] == ['A9']
    assert '重複' in capsys.readouterr().err


def test_approximate_attribution_is_excluded_from_eval_medians() -> None:
    records = [_rec('E1', 'c', 1), _rec('E2', 'c', 2), _rec('E3', 'c', 3)]
    evals = {
        ('pj', 'E1'): {'attribution': 'exact', 'tool_calls': 10},
        ('pj', 'E2'): {'attribution': 'exact', 'tool_calls': 20},
        ('pj', 'E3'): {'attribution': 'approximate', 'tool_calls': 1000},
    }
    lines = bench_report.render(records, None, evals)

    assert _cell(lines, 'tool_calls') == '15'  # tool_calls: exact 2 件の中央値 (approximate の 1000 は入らない)
    assert any('exact 2 件' in ln and 'approximate 1 件を除外' in ln for ln in lines)


def test_deny_pattern_matches_column_is_rendered() -> None:
    records = [_rec('D1', 'c', 1)]
    evals = {('pj', 'D1'): {'attribution': 'exact', 'deny_pattern_matches': 3}}
    header, _, row = bench_report.render(records, None, evals)[:3]

    cols = [c.strip() for c in header.strip('|').split('|')]
    assert 'deny_pattern_matches' in cols
    assert row.strip('|').split('|')[cols.index('deny_pattern_matches')].strip() == '3'


def _spread_cells(records: list[dict]) -> list[str]:
    header, _, row = bench_report.render(records, None)[:3]
    cols = [c.strip() for c in header.strip('|').split('|')]
    cells = [c.strip() for c in row.strip('|').split('|')]
    return [cells[cols.index(h)] for h in bench_report.SPREAD_HEADERS]


def _tok(input_tokens: int | None, output_tokens: int | None, cache_read: int = 0, cache_create: int = 0) -> dict:
    return {
        'input_tokens': input_tokens,
        'output_tokens': output_tokens,
        'cache_read_tokens': cache_read,
        'cache_creation_tokens': cache_create,
    }


def test_spread_columns_show_min_to_max_and_skip_unknown() -> None:
    records = [
        _rec('S1', 'c', 1, wall_clock_sec=50.0, **_tok(10, 100)),
        _rec('S2', 'c', 2, wall_clock_sec=90.0, **_tok(20, 300)),
        _rec('S3', 'c', 3, wall_clock_sec=None, **_tok(None, None)),  # unknown: どちらの幅にも入らない
        _rec('S4', 'c', 4, wall_clock_sec=70.0, **_tok(5, 200)),
    ]
    assert _spread_cells(records) == ['50〜90', '110〜320']


def test_token_total_skips_trials_with_any_missing_kind() -> None:
    # S3 は 4 種のうち 1 種 (output) が欠損. 測れた分だけ足すと 10 になり幅が 10〜320 に歪む
    records = [
        _rec('P1', 'c', 1, **_tok(10, 100)),
        _rec('P2', 'c', 2, **_tok(20, 300)),
        _rec('P3', 'c', 3, **_tok(10, None)),
    ]
    assert _spread_cells(records)[1] == '110〜320'


def test_bool_is_not_counted_as_a_number() -> None:
    # bool は int のサブクラスだが数値として扱わない. True を 1 と数えると幅も中央値も狂う
    records = [
        _rec('B1', 'c', 1, **_tok(10, 5)),
        _rec('B2', 'c', 2, **_tok(10, True)),  # token 欠損扱い: 幅に入らない
        _rec('B3', 'c', 3, wall_clock_sec=True),  # 時間も欠損扱い
    ]
    lines = bench_report.render(records, None)
    assert _cell(lines, 'tokens合計 最小〜最大') == '-'  # 有効な合計は B1 の 1 件だけ
    assert _cell(lines, 'wall_clock_sec 最小〜最大') == '60〜60'  # B3 の True は除かれ、B1/B2 の 60.0 だけが残る


def test_spread_columns_are_dash_for_single_trial() -> None:
    assert _spread_cells([_rec('S1', 'c', 1)]) == ['-', '-']
