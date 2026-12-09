# ruff: noqa: CPY001
"""テスト全体の共通設定."""

from __future__ import annotations

import importlib.abc
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import sys
import types

import pytest


# mutmut (Issue #161) は変異を `squad.watchd` という名前で記録する。テストは `squad/` を sys.path に入れて
# `import watchd` するので、mutmut の下でだけ `import watchd` を `squad.watchd` という名前で読み込ませる。
# `squad` は squad/squad.py のモジュール名でもあるので、パッケージとしては import しない。
# 読み込みはテストの import まで遅らせる (watchd は import 時に関数を呼ぶので、conftest で読むと mutmut の
# 確認用の失敗が conftest の失敗になり、mutmut が止まる)。手順は docs/benchmark.md
class _WatchdAsMutmutName(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """`import watchd` を、関数の `__module__` が `squad.watchd` になる形で読み込む."""

    path = Path(__file__).resolve().parent.parent / 'squad' / 'watchd.py'

    def find_spec(
        self, name: str, path: object = None, target: object = None
    ) -> importlib.machinery.ModuleSpec | None:
        return importlib.util.spec_from_file_location(name, self.path, loader=self) if name == 'watchd' else None

    def exec_module(self, module: types.ModuleType) -> None:
        module.__name__ = 'squad.watchd'
        sys.modules['squad.watchd'] = module  # dataclass は sys.modules から __module__ を引く
        exec(compile(self.path.read_text(encoding='utf-8'), str(self.path), 'exec'), module.__dict__)  # noqa: S102


if os.environ.get('MUTANT_UNDER_TEST'):
    sys.meta_path.insert(0, _WatchdAsMutmutName())


@pytest.fixture(autouse=True)
def _isolate_state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Watchd が Dispatcher に送るたびに state/dispatcher.json へ書くので、本番の squad/state に書かせない.

    個々のテストが SQUAD_STATE_DIR を設定すればそちらが優先される。
    """
    monkeypatch.setenv('SQUAD_STATE_DIR', str(tmp_path / '_state'))
