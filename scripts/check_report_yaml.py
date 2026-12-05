#!/usr/bin/env python3
# ruff: noqa: CPY001
"""report YAML のスキーマ検証スクリプト.

task 側には check_task_yaml.py があるが、report 側には無かった。worker が
`status: completed` と書けばそのまま通る状態で、実測で 2 つの穴が見つかった:

1. **検証したことにできる**: `verify:` のある task でも、verifier を呼ばずに
   自己申告で `verify_status: pass` と書ける。Opencode / Codex worker には
   verifier サブエージェントが無いため、実際に自己採点になっていた。
2. **判断を隠せる**: 仕様が曖昧な箇所を自分で解釈して押し通しても、report の
   言い回しでそれを消せる。Issue #34 の実測では、受け入れ条件と実装が
   厳密には一致しないことを worker が report に書かずに済ませていた
   (同じ曖昧さを Sonnet の verifier は指摘できた)。

このスクリプトは「良い判断をさせる」ことはできないが、
**判断したことを隠せなくする / 検証を省いたことを隠せなくする** ことはできる。
内容の当否は判定せず、開示されているかどうかだけを機械的に見る。

使い方:
  check_report_yaml.py <report.yaml> [...]   指定した report YAML を検査する
  check_report_yaml.py --all                 queue/projects/*/reports/*.yaml 全件

exit code は NG が 1 件でもあれば 1。WARN では落とさない (fail-soft)。
"""

from __future__ import annotations

import glob
import os
from pathlib import Path
import re
import sys

import yaml

# 走査対象の squad root は _repo_root() で解決する。スクリプト位置に固定すると、
# 別の squad root (検証用のコピー等) に対して実行しても本物の queue を走査してしまい、
# task_id 重複を誤検出する。テストが開発者の queue の中身に依存する原因でもあった。
REPORT_GLOB_PATTERNS = ('queue/projects/*/reports/*.yaml',)
# 「未記入」とみなす値。assumptions に "none" と明記するのは有効な回答なので含めない。
PLACEHOLDER_VALUES = ('-', 'n/a', 'tbd', '')
# 検証を要求しない report 種別 (verdict 自体 / cross-review は別 schema)
SKIP_VERDICT_SUFFIXES = ('_verdict.yaml', '_review.yaml')
# 途中停止の理由 (#54)。空・未記入は「止めていない」扱いで OK
VALID_STOP_REASONS = ('budget_exceeded', 'verify_exhausted', 'blocked_by_user', 'approval_denied', 'other')
# kioku-mesh の observation_id (#58)。kioku-mesh には問い合わせない (Squad 単体でも通すため)
OBSERVATION_ID_RE = re.compile(r'[0-9a-f]{32}')
# 列挙値の欄 (queue/templates/report.yaml)。agent の値は check_task_yaml.py の VALID_AGENTS と同じ
ENUM_FIELDS = {
    'agent': ('claude', 'codex', 'opencode'),
    'author_agent': ('claude', 'codex', 'opencode'),
    'status': ('completed', 'failed', 'blocked'),
    'verify_status': ('pass', 'fail', 'skipped'),
}
SUMMARY_MAX_LINES = 10


class Result:
    """1 検査項目の結果 (項目番号 + OK/NG/WARN + 理由)."""

    def __init__(self, item: int, status: str, reason: str) -> None:
        self.item = item
        self.status = status
        self.reason = reason


def is_blank(value: object) -> bool:
    """未記入 (プレースホルダ含む) かどうか."""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() in PLACEHOLDER_VALUES
    if isinstance(value, (list, tuple, dict)):
        return len(value) == 0
    return False


def find_task_yaml(report_path: Path, data: dict) -> Path | None:
    """Report に対応する task YAML を探す (reports/ の隣の tasks/).

    配達時に watchd が tasks/archive/<worker>_<task_id>.yaml へ退避する (SQUAD-355) ので、tasks/ 直下が
    無いか別 task に変わっていればそちらを見る。
    """
    worker = data.get('worker')
    if not isinstance(worker, str) or not worker:
        return None
    tasks = report_path.parent.parent / 'tasks'
    candidate = tasks / f'{worker}.yaml'
    task_id = str(data.get('task_id') or '')
    if task_id and not _has_task_id(candidate, task_id):
        stem = glob.escape(f'{worker}_{re.sub(r"[^\w.-]", "_", task_id)}')
        archived = [
            p
            for p in [*(tasks / 'archive').glob(f'{stem}.yaml'), *(tasks / 'archive').glob(f'{stem}_*.yaml')]
            if _has_task_id(p, task_id)
        ]
        if archived:
            return max(archived, key=lambda p: p.stat().st_mtime)
    return candidate if candidate.is_file() else None


def _has_task_id(path: Path, task_id: str) -> bool:
    task, _err = load_yaml(path)
    return task is not None and str(task.get('task_id')) == task_id


def load_yaml(path: Path) -> tuple[dict | None, str]:
    """YAML を dict として読む。失敗理由は文字列で返す (例外は投げない)."""
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        return None, str(e)
    if not isinstance(data, dict):
        return None, 'top-level が mapping ではありません'
    return data, ''


def check_assumptions(data: dict) -> Result:
    """項目1: 仕様が沈黙していて自分で決めた点が開示されているか.

    内容の当否は見ない。書いてあるか (無ければ "none" と明記してあるか) だけを見る。
    """
    if 'assumptions' not in data:
        return Result(
            1,
            'NG',
            'assumptions がありません。仕様が沈黙していて自分で決めた点を列挙するか、'
            '無ければ "none" と明記してください',
        )
    if is_blank(data.get('assumptions')):
        return Result(1, 'NG', 'assumptions が空です。無いなら "none" と明記してください')
    return Result(1, 'OK', 'assumptions: 記載あり')


def check_verdict(report_path: Path, data: dict) -> list[Result]:
    """項目2-3: verify: のある task を completed と報告するなら、独立検証の証拠を要求する."""
    results: list[Result] = []
    if report_path.name.endswith(SKIP_VERDICT_SUFFIXES):
        results.append(Result(2, 'OK', 'verdict / review report のため対象外'))
        return results

    task_path = find_task_yaml(report_path, data)
    if task_path is None:
        results.append(Result(2, 'WARN', '対応する task YAML が見つからず、検証要否を判定できません'))
        return results
    task, err = load_yaml(task_path)
    if task is None:
        results.append(Result(2, 'WARN', f'task YAML を読めません ({task_path}): {err}'))
        return results
    if is_blank(task.get('verify')):
        results.append(Result(2, 'OK', 'task に verify: が無いため独立検証は不要'))
        return results
    if data.get('status') != 'completed':
        results.append(Result(2, 'OK', f'status={data.get("status")!r} のため独立検証は必須ではありません'))
        return results

    verdict_path = data.get('verdict_path')
    if is_blank(verdict_path):
        results.append(
            Result(
                2,
                'NG',
                'task に verify: があり completed と報告していますが verdict_path が空です。'
                'scripts/verify-task.sh で独立検証を実行してください (自己申告の pass は不可)',
            )
        )
        return results

    vp = Path(str(verdict_path))
    if not vp.is_absolute():
        vp = report_path.parent / vp
    if not vp.is_file():
        results.append(Result(2, 'NG', f'verdict_path のファイルがありません: {verdict_path}'))
        return results
    results.append(Result(2, 'OK', f'verdict_path: {verdict_path}'))

    verdict, err = load_yaml(vp)
    if verdict is None:
        results.append(Result(3, 'NG', f'verdict を読めません: {err}'))
        return results
    result_value = verdict.get('result')
    if result_value != 'pass':
        results.append(
            Result(3, 'NG', f'verdict の result が {result_value!r} です (completed と報告できるのは pass のときだけ)')
        )
        return results
    if verdict.get('task_id') != data.get('task_id'):
        results.append(
            Result(
                3,
                'NG',
                f'verdict の task_id ({verdict.get("task_id")!r}) が report ({data.get("task_id")!r}) と一致しません',
            )
        )
        return results
    results.append(Result(3, 'OK', 'verdict: result=pass、task_id も一致'))
    return results


def check_stop_reason(data: dict) -> Result:
    """stop_reason は任意。書いたなら値域内であること (#54)."""
    reason = data.get('stop_reason')
    if is_blank(reason):
        return Result(4, 'OK', 'stop_reason なし')
    if reason not in VALID_STOP_REASONS:
        return Result(4, 'NG', f'stop_reason が不正です: {reason!r} (期待: {VALID_STOP_REASONS})')
    return Result(4, 'OK', f'stop_reason: {reason}')


def check_memory_refs(data: dict) -> Result:
    """memory_refs は任意。書いたなら kioku-mesh の observation_id (32 桁 16 進) の list であること (#58)."""
    refs = data.get('memory_refs')
    if refs is None or refs == []:  # {} や '' は書き間違いとして下で NG にする
        return Result(5, 'OK', 'memory_refs なし')
    if not isinstance(refs, list):
        return Result(5, 'NG', f'memory_refs は list で書いてください: {refs!r}')
    bad = [r for r in refs if not (isinstance(r, str) and OBSERVATION_ID_RE.fullmatch(r))]
    if bad:
        return Result(5, 'NG', f'memory_refs に observation_id (32 桁 16 進) でない値があります: {bad!r}')
    return Result(5, 'OK', f'memory_refs: {len(refs)} 件')


def check_fields(report_path: Path, data: dict) -> list[Result]:
    """列挙値の欄・summary の行数・details_path の実在 (項目 6).

    値が列挙の外なら NG。欄が無いときと summary が長いときは WARN (古い report を落とさないため)。
    verdict / review report は別 schema なので見ない。
    """
    if report_path.name.endswith(SKIP_VERDICT_SUFFIXES):
        return [Result(6, 'OK', 'verdict / review report のため対象外')]
    results = []
    for key, allowed in ENUM_FIELDS.items():
        value = data.get(key)
        if value is None:
            results.append(Result(6, 'WARN', f'{key} がありません (期待: {" | ".join(allowed)})'))
        elif value not in allowed:
            results.append(Result(6, 'NG', f'{key} が不正です: {value!r} (期待: {" | ".join(allowed)})'))
    summary = data.get('summary')
    if isinstance(summary, str) and len(summary.strip().splitlines()) > SUMMARY_MAX_LINES:
        results.append(Result(6, 'WARN', f'summary が {SUMMARY_MAX_LINES} 行を超えています。詳細は details_path へ'))
    details = data.get('details_path')
    if isinstance(details, str) and details.strip():
        if not os.path.isabs(details) or not Path(details).is_file():
            results.append(Result(6, 'NG', f'details_path は実在する絶対パスにしてください: {details!r}'))
    return results or [Result(6, 'OK', '列挙値・summary・details_path')]


def check_report_yaml(path: Path) -> list[Result]:
    """1 ファイルの全検査項目を実行し、結果を蓄積して返す (例外は握って NG 報告)."""
    data, err = load_yaml(path)
    if data is None:
        return [Result(0, 'NG', f'parse できません: {err}')]
    results = [check_assumptions(data)]
    results.extend(check_verdict(path, data))
    results.append(check_stop_reason(data))
    results.append(check_memory_refs(data))
    results.extend(check_fields(path, data))
    return results


def _repo_root() -> Path:
    """走査対象の squad root を返す (呼び出しのたびに環境変数を見る).

    import 時に固定すると、テストや別 root からの実行で差し替えられない。
    """
    return Path(os.environ.get('SQUAD_ROOT') or Path(__file__).resolve().parent.parent)


def find_repo_report_yaml_files() -> list[Path]:
    files: list[Path] = []
    for pattern in REPORT_GLOB_PATTERNS:
        files.extend(sorted(_repo_root().glob(pattern)))
    return files


def print_file_results(path: Path, results: list[Result]) -> bool:
    has_ng = any(r.status == 'NG' for r in results)
    print(f'{path}:')
    for r in results:
        print(f'  [{r.item}] {r.status}: {r.reason}')
    return has_ng


def main(argv: list[str]) -> int:
    if not argv:
        print('usage: check_report_yaml.py <report.yaml> [...] | --all', file=sys.stderr)
        return 1

    targets = find_repo_report_yaml_files() if argv == ['--all'] else [Path(a).resolve() for a in argv]

    ng_count = 0
    for path in targets:
        if print_file_results(path, check_report_yaml(path)):
            ng_count += 1

    print(f'\n合計: {len(targets)} ファイル, NG {ng_count} 件')
    return 1 if ng_count else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
