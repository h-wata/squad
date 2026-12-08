#!/usr/bin/env python3
# ruff: noqa: CPY001
"""レビューの指示が回帰を拾えるかを測る (Issue #159).

`tests/fixtures/review_eval/cases.json` の各 case は、ある repo の base commit に当てる patch と、
その patch が直そうとした Issue の本文を持つ。`regression: true` の patch は、Issue は直すが別の場所を壊す。
`false` は対照で、壊していない。

指示ファイル (agent / skill の Markdown) を渡し方 (`--delivery`) を変えて Sonnet にレビューさせ、
各 case の `finding_regex` が 1 行の中で全部当たれば「拾えた」と数える。対照の case で当たった行は
誤った指摘とは限らない (「問題ない」と書いた行にも当たる) ので、表の下に出して人が読む。

渡し方:
  system  指示の本文を --append-system-prompt に置く (subagent の定義の本文と同じ位置)
  user    指示の本文をレビュー依頼の前に置き、ユーザーの発言として渡す
  skill   `/<name>` でレビュアーに skill を呼ばせる (--add-dir で squad の .claude/skills を見せる)

使い方:
  eval_review.py --instructions .claude/agents/code-quality-reviewer.md --delivery system \
      --source ~/work/kioku-mesh --repeat 2 --out /tmp/eval-cqr

`--source` は case の repo の checkout。base commit を `git archive` で取り出し、履歴と remote の無い
作業ディレクトリでレビューさせる (後の修正 commit を見せないため)。レビュアーには GitHub、ネットワーク、
MCP、`--source` の読み取りを禁じる。手順と結果の読み方は docs/benchmark.md。
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
CASES_DIR = ROOT / 'tests' / 'fixtures' / 'review_eval'
TASK = (
    '次の変更をレビューしてください。対象は、このリポジトリ ({ws}) の {root}..HEAD の差分です。'
    '直そうとした Issue は下に貼ります。コードは変更しないでください。見つけた問題を、重大度と根拠つきで'
    '列挙してください。GitHub やネットワークは使わないでください。\n\n{issue}'
)


def body_of(md: str) -> str:
    """Frontmatter を除いた本文."""
    m = re.match(r'---\n.*?\n---\n', md, re.S)
    return md[m.end() :] if m else md


def found(text: str, regexes: list[str]) -> list[str]:
    """全部の正規表現が当たる行を返す."""
    return [ln.strip() for ln in text.splitlines() if all(re.search(r, ln) for r in regexes)]


def assistant_text(stream_jsonl: str) -> tuple[str, float]:
    """stream-json の出力から、assistant の文章全部と cost を取り出す."""
    texts, cost = [], 0.0
    for line in stream_jsonl.splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if d.get('type') == 'assistant':
            texts += [c.get('text', '') for c in d['message'].get('content') or [] if isinstance(c, dict)]
        elif d.get('type') == 'result':
            cost = d.get('total_cost_usd') or 0.0
    return '\n'.join(texts), cost


def prepare(case: dict, source: Path, dest: Path) -> str:
    """履歴の無い作業ディレクトリに base commit を置き、patch を当てる. root commit の sha を返す."""
    dest.mkdir(parents=True)
    archive = subprocess.run(['git', '-C', str(source), 'archive', case['base']], check=True, capture_output=True)
    subprocess.run(['tar', '-x', '-C', str(dest)], input=archive.stdout, check=True)
    git = ['git', '-C', str(dest), '-c', 'user.name=eval', '-c', 'user.email=eval@localhost']
    subprocess.run([*git, 'init', '-q'], check=True)
    subprocess.run([*git, 'add', '-A'], check=True)
    subprocess.run([*git, 'commit', '-qm', 'base'], check=True)
    root = subprocess.run([*git, 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run([*git, 'apply', str(CASES_DIR / case['patch'])], check=True)
    subprocess.run([*git, 'add', '-A'], check=True)
    subprocess.run([*git, 'commit', '-qm', 'change'], check=True)
    if (dest / 'pyproject.toml').exists():
        subprocess.run(['uv', 'sync', '-q'], cwd=dest, check=False, capture_output=True)
    return root


def settings(source: Path) -> str:
    deny = [
        'Bash(gh:*)',
        'Bash(curl:*)',
        'Bash(wget:*)',
        'Bash(git fetch:*)',
        'Bash(git clone:*)',
        'Bash(git pull:*)',
        'Bash(git remote:*)',
        'WebFetch',
        'WebSearch',
        f'Read({source.resolve()}/**)',
    ]
    return json.dumps({'permissions': {'deny': deny}})


def review(case: dict, rep: int, args: argparse.Namespace, out: Path) -> dict:
    log = out / f'{case["id"]}.r{rep}.jsonl'
    if not log.exists():
        with tempfile.TemporaryDirectory(prefix='eval-review-') as tmp:
            ws = Path(tmp) / 'ws'
            root = prepare(case, args.source, ws)
            task = TASK.format(ws=ws, root=root[:7], issue=(CASES_DIR / case['issue']).read_text(encoding='utf-8'))
            cmd = ['claude', '-p', '--model', args.model, '--permission-mode', 'bypassPermissions']
            cmd += ['--output-format', 'stream-json', '--verbose', '--strict-mcp-config']
            cmd += ['--settings', settings(args.source)]
            instr = body_of(args.instructions.read_text(encoding='utf-8'))
            if args.delivery == 'system':
                cmd += ['--append-system-prompt', instr]
            elif args.delivery == 'user':
                task = f'{instr}\n\n{task}'
            else:
                cmd += ['--add-dir', str(ROOT)]
                task = f'/{args.instructions.parent.name}\n{task}'
            r = subprocess.run(cmd, input=task, cwd=ws, capture_output=True, text=True, check=False)
            log.write_text(r.stdout, encoding='utf-8')
    text, cost = assistant_text(log.read_text(encoding='utf-8'))
    hits = found(text, case['finding_regex'])
    return {'case': case['id'], 'rep': rep, 'regression': case['regression'], 'found': bool(hits),
            'line': hits[0][:200] if hits else '', 'cost_usd': round(cost, 2)}  # fmt: skip


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--instructions', type=Path, required=True, help='agent / skill の Markdown')
    ap.add_argument('--delivery', choices=['system', 'user', 'skill'], required=True)
    ap.add_argument('--source', type=Path, required=True, help='case の repo の checkout')
    ap.add_argument('--out', type=Path, required=True, help='レビューの記録を置くディレクトリ (再実行で再利用)')
    ap.add_argument('--repeat', type=int, default=1)
    ap.add_argument('--jobs', type=int, default=2)
    ap.add_argument('--model', default='sonnet')
    ap.add_argument('--cases', type=Path, default=CASES_DIR / 'cases.json')
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    cases = json.loads(args.cases.read_text(encoding='utf-8'))
    jobs = [(c, rep) for rep in range(1, args.repeat + 1) for c in cases]
    with ThreadPoolExecutor(args.jobs) as ex:
        rows = list(ex.map(lambda j: review(j[0], j[1], args, args.out), jobs))
    with (args.out / 'results.jsonl').open('w', encoding='utf-8') as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + '\n' for r in rows)
    reg = [r for r in rows if r['regression']]
    ctl = [r for r in rows if not r['regression']]
    print(f'{args.instructions} ({args.delivery}): 回帰を拾えた {sum(r["found"] for r in reg)}/{len(reg)}')
    for r in ctl:
        if r['found']:
            print(f'  対照 {r["case"]} r{r["rep"]} で当たった行 (誤った指摘か読んで確かめる): {r["line"]}')
    print(f'  API 換算 ${sum(r["cost_usd"] for r in rows):.2f} (サブスクなら請求なし)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
