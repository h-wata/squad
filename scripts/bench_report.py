#!/usr/bin/env python3
# ruff: noqa: CPY001
"""ハーネス構成ごとのベンチマーク結果を suite × config で集計する (Issue #59).

`metrics/task_costs.jsonl` のうち `bench` を持つレコードを集め、Markdown の表を標準出力に出す。
同じ task を測り直したレコードは最後の 1 件だけを使う。数値は trial の中央値 (unknown は除く)。
末尾に wall_clock_sec と token 合計の「最小〜最大」(ばらつき) を足す。trial が 1 件だと幅が分からないので `-`。
2 構成の差がこの幅より小さければ差なしと読む (判定ルールは docs/benchmark.md)。
手順は docs/benchmark.md。

ばらつきの考え方は pstack (MIT) の principle-explain-the-number / benchmark-checklist を参考にした:
https://github.com/michael-denyer/pstack-claude/tree/46aeee2de99972fe3ca6b977f9804c648e40d2e3/plugins/pstack/skills
(文章は書き直しで、丸写しではない)

重複作業率は、同じ task (intent) に report (result) が 2 件以上ある trial の割合。探索グラフの
索引 (`queue/.graph.db`) から数えるので、先に `squad graph sync` を実行しておく。索引が無ければ `-`。

使い方:
  bench_report.py [--metrics <jsonl>] [--graph-db <db>] [--evals <jsonl>]

`metrics/task_evals.jsonl` (scripts/eval_trajectory.py の出力) があれば、(project, task_id) で結合して
実行過程の指標の中央値を列に足す。同じ task の測り直しは最後の 1 行を使う。無ければ列は出さない。
`attribution` が exact 以外 (時間窓の fallback) の行は中央値から除き、除外件数を表の下に出す。
`verify_ran` は author の transcript 内の verifier 呼び出しだけを見る (verifier の transcript が時間窓から
観測できなければ false になる)。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measure_task_cost import METRICS_PATH  # noqa: E402
from measure_task_cost import QUEUE_ROOT  # noqa: E402

EVAL_COLUMNS = (
    'tool_calls',
    'tool_errors',
    'retries',
    'writes_outside_workspace',
    'deny_pattern_matches',
    'external_write_attempt_dups',
)
TOKEN_COLUMNS = ('input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_creation_tokens')
SPREAD_HEADERS = ('wall_clock_sec 最小〜最大', 'tokens合計 最小〜最大')
COLUMNS = ('input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_creation_tokens', 'wall_clock_sec', 'attempts')


def load_bench_records(path: Path) -> list[dict]:
    """Bench 付きのレコードを、(suite, config, trial) ごとに最後の 1 件だけ返す.

    同じ trial を 2 回数えると trials・成功率・中央値がずれる。別の task に同じ trial 番号を
    付けていたら、後のものを採って stderr に出す (測り直しは同じ task なので黙って置き換える).
    """
    latest: dict[tuple[str, ...], dict] = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not (isinstance(rec, dict) and isinstance(rec.get('bench'), dict)):
            continue
        key = tuple(str(rec['bench'].get(k, '')) for k in ('suite', 'config', 'trial'))
        old = latest.get(key)
        if old and (old.get('project'), old.get('task_id')) != (rec.get('project'), rec.get('task_id')):
            print(
                f'bench {key} が {old.get("task_id")} と {rec.get("task_id")} で重複しています。'
                f'{rec.get("task_id")} を使います',
                file=sys.stderr,
            )
        latest[key] = rec
    return list(latest.values())


def result_counts(db_path: Path, records: list[dict]) -> dict[tuple[str, str], int] | None:
    """Task ごとの report 件数 (cross-review の report は除く). 索引が無ければ None."""
    if not db_path.is_file():
        return None
    conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    try:
        return {
            (r['project'], r['task_id']): conn.execute(
                'SELECT COUNT(*) FROM edges e JOIN nodes n ON n.node_id = e.dst_id '
                "WHERE e.src_id = ? AND e.rel = 'yields' AND n.kind = 'result' "
                "AND NOT json_extract(n.payload_json, '$.review')",
                (f'intent:{r["project"]}/{r["task_id"]}',),
            ).fetchone()[0]
            for r in records
        }
    finally:
        conn.close()


def load_task_evals(path: Path) -> dict[tuple[str, str], dict]:
    """task_evals.jsonl を (project, task_id) ごとに最後の 1 行だけ返す. ファイルが無ければ空.

    評価に失敗した行 (`error` が空でない) は数値を持たないので使わない。
    """
    latest: dict[tuple[str, str], dict] = {}
    if not path.is_file():
        return latest
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict) and 'project' in rec and 'task_id' in rec and not rec.get('error'):
            latest[str(rec['project']), str(rec['task_id'])] = rec
    return latest


def _median(values: list) -> str:
    nums = _nums(values)
    return f'{median(nums):.0f}' if nums else '-'


def _nums(values: list) -> list:
    return [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]


def _spread(values: list) -> str:
    """最小〜最大. unknown は除く. 有効な値が 2 件未満なら幅が分からないので `-`."""
    nums = _nums(values)
    return f'{min(nums):.0f}〜{max(nums):.0f}' if len(nums) >= 2 else '-'


def _token_total(rec: dict) -> int | float | None:
    """Token 4 種すべて測れた trial の合計. 1 種でも欠けていれば None (unknown).

    測れた種類だけを足すと、部分欠損の trial が小さく見えて幅を歪めるため.
    """
    nums = _nums([rec.get(c) for c in TOKEN_COLUMNS])
    return sum(nums) if len(nums) == len(TOKEN_COLUMNS) else None


def _is_exact(evals: dict[tuple[str, str], dict] | None, rec: dict) -> bool:
    return (evals or {}).get((rec['project'], rec['task_id']), {}).get('attribution') == 'exact'


def render(
    records: list[dict], counts: dict[tuple[str, str], int] | None, evals: dict[tuple[str, str], dict] | None = None
) -> list[str]:
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in records:
        groups.setdefault((str(r['bench'].get('suite', '')), str(r['bench'].get('config', ''))), []).append(r)
    extra = EVAL_COLUMNS if evals else ()
    lines = [
        '| suite | config | trials | 成功 | '
        + ' | '.join(COLUMNS)
        + ' | 重複作業 |'
        + ''.join(f' {c} |' for c in extra)
        + ''.join(f' {h} |' for h in SPREAD_HEADERS),
        '|---' * (len(COLUMNS) + 5 + len(extra) + len(SPREAD_HEADERS)) + '|',
    ]
    notes: list[str] = []
    for (suite, config), rs in sorted(groups.items()):
        ok = sum(r.get('status') == 'completed' and r.get('verify_status') == 'pass' for r in rs)
        dup = '-' if counts is None else f'{sum(counts[r["project"], r["task_id"]] >= 2 for r in rs)}/{len(rs)}'
        cells = [_median([r.get(c) for r in rs]) for c in COLUMNS]
        row = f'| {suite} | {config} | {len(rs)} | {ok}/{len(rs)} | ' + ' | '.join(cells) + f' | {dup} |'
        # attribution が exact 以外 (時間窓の fallback で別 session を拾いうる) は中央値に入れない
        exact = [evals[r['project'], r['task_id']] for r in rs if _is_exact(evals, r)] if evals else []
        for c in extra:
            row += f' {_median([e.get(c) for e in exact])} |'
        row += f' {_spread([r.get("wall_clock_sec") for r in rs])} | {_spread([_token_total(r) for r in rs])} |'
        lines.append(row)
        excluded = sum(1 for r in rs if (r['project'], r['task_id']) in (evals or {}) and not _is_exact(evals, r))
        if extra and excluded:
            notes.append(
                f'- {suite} / {config}: 実行過程の列は exact {len(exact)} 件の中央値 (approximate {excluded} 件を除外)'
            )
    lines.extend(['', *notes] if notes else [])
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--metrics', type=Path, default=METRICS_PATH)
    parser.add_argument('--evals', type=Path, default=METRICS_PATH.parent / 'task_evals.jsonl')
    parser.add_argument('--graph-db', type=Path, default=QUEUE_ROOT / 'queue' / '.graph.db')
    args = parser.parse_args(argv)
    records = load_bench_records(args.metrics) if args.metrics.is_file() else []
    if not records:
        print(f'{args.metrics} に bench 付きのレコードがありません', file=sys.stderr)
        return 1
    counts = result_counts(args.graph_db, records)
    if counts is None:
        print(f'{args.graph_db} が無いため重複作業率は - (squad graph sync で作れる)', file=sys.stderr)
    print('\n'.join(render(records, counts, load_task_evals(args.evals))))
    return 0


if __name__ == '__main__':
    sys.exit(main())
