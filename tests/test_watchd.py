#!/usr/bin/env python3
# ruff: noqa: CPY001
"""squad.watchd の振る舞いテスト (ledger 以外).

report-bridge ループ・停止検知・discovery/inbox・.squad_session 絞り込みを、tmux は
FakeTmux (subprocess を使わない) に差し替えて検証する。旧 test_watch_report_bridge.sh
(実 tmux スタブプロセスを起動する結合テスト) と同じ観点を、プロセスを跨がず Watcher
クラスを直接呼び出す形で確認する (Issue #26)。
"""

from __future__ import annotations

import json
import re
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'squad'))
from ledger import BACKOFF_SECONDS  # noqa: E402
from ledger import delivery_key  # noqa: E402
from ledger import report_identity  # noqa: E402
import watchd  # noqa: E402
from watchd import Config  # noqa: E402
from watchd import posix_cksum  # noqa: E402
from watchd import resolve_next  # noqa: E402
from squad import tmux_target  # noqa: E402
from watchd import Watcher  # noqa: E402
from watchd import WORKER_WINDOW  # noqa: E402


def cksum_key(text: str) -> str:
    """外部 coreutils cksum を oracle にした旧 dedup key (実装に依存しない照合用)."""
    out = subprocess.run(['cksum'], input=text.encode(), capture_output=True, check=True).stdout
    return out.split()[0].decode()


class FakeTmux:
    """tmux 呼び出しを記録するだけのスタブ (実 tmux を一切叩かない)."""

    def __init__(self, session: str, panes: set[str] | None = None) -> None:
        self.session = session
        self.panes = (
            panes
            if panes is not None
            else {f'{session}:{w}' for w in ('dispatcher', 'w1', 'w2', 'w3', 'w4', 'term', 'aux')}
        )
        self.sent: list[tuple[str, str]] = []
        self.captures: dict[str, list[str]] = {}  # pane -> 順に返す capture 内容 (末尾を使い回す)
        self.fail_send = False

    def has_session(self) -> bool:
        return True

    def target(self, name: str) -> str:
        windows = [p.split(':', 1)[1] for p in self.panes if p.startswith(f'{self.session}:')]
        return tmux_target(self.session, name, windows)

    def pane_exists(self, pane: str) -> bool:
        return pane in self.panes

    def capture(self, pane: str, lines: int = 40) -> str:
        q = self.captures.get(pane)
        if not q:
            return ''
        return q.pop(0) if len(q) > 1 else q[0]

    def send_keys(self, pane: str, keys: str) -> bool:
        if self.fail_send:
            return False
        self.sent.append((pane, keys))
        return True


def make_project(queue: Path, name: str, session: str | None = None) -> Path:
    d = queue / 'projects' / name
    (d / 'reports').mkdir(parents=True)
    (d / 'tasks').mkdir(parents=True)
    if session:
        (d / '.squad_session').write_text(session + '\n')
    return d


ID1 = '11111111-1111-4111-8111-111111111111'
ID2 = '22222222-2222-4222-8222-222222222222'


def write_report(
    d: Path, name: str = 'worker1_report.yaml', report_id: str | None = ID1, status: str = 'completed', **extra: str
) -> Path:
    """Write a schema 準拠の report (report_id=None で ID 欠落の legacy report)."""
    lines = [f'report_id: "{report_id}"'] if report_id else []
    lines += [f'status: {status}', *[f'{k}: {v}' for k, v in extra.items()]]
    p = d / 'reports' / name
    p.write_text('\n'.join(lines) + '\n')
    return p


def notifications(sent: list[tuple[str, str]], marker: str = '[REPORT ') -> list[str]:
    """report-bridge が送った本文だけ抜き出す (Enter や他の nudge を除外)."""
    return [m for _, m in sent if marker in m]


def queued(w: Watcher, marker: str = '[REPORT ') -> list[str]:
    """通知 queue (未 ack) に積まれた本文だけ抜き出す (SQUAD-220: Pane 直送の代わり)."""
    return [e['message'] for e in w.nq.unacked() if marker in e['message']]


@pytest.fixture
def watcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Watcher, Path]:
    # hook state を tmp に隔離する。しないと開発機の squad/state/w*.json を読み、
    # 直近に hook が動いたかどうかで stall 判定の合否が変わる。
    monkeypatch.setenv('SQUAD_STATE_DIR', str(tmp_path / 'state'))
    queue = tmp_path / 'queue'
    # SQUAD-226: queue 経路は opt-in。queue の振る舞いを見るテストは明示的に有効化する。
    cfg = Config(
        session='testsess',
        default_owner='not-this-session',
        queue_dir=queue,
        interval=1,
        lease_seconds=60,
        notify_queue_enabled=True,
    )
    w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
    w.sleep = lambda _s: None  # テストを待たせない
    return w, queue


class TestReportBridge:
    def test_new_report_notified_once(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)
        w.refresh_owned_projects()
        w.report_bridge()
        assert w.tmux.sent == []  # SQUAD-220: report は Pane 直送せず queue へ積む
        assert len(queued(w)) == 1
        assert 'worker1_report.yaml' in queued(w)[0]
        w.report_bridge()  # 同じサイクルをもう一度回しても再送しない
        assert len(queued(w)) == 1

    def test_notification_carries_machine_readable_identity(self, watcher: tuple[Watcher, Path]) -> None:
        """Dispatcher が重複判定に使う識別子が 1 行で届く (SQUAD-215 設計)."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, task_id='SQUAD-216', git_head='deadbeef')
        w.refresh_owned_projects()
        w.report_bridge()
        msg = queued(w)[0]
        assert 'project=pj' in msg
        assert 'worker=1' in msg
        assert 'task_id=SQUAD-216' in msg
        assert f'report_id={ID1}' in msg
        assert 'content_sha256=' in msg
        assert 'git_head=deadbeef' in msg
        assert 'attempt=1' in msg
        assert '\n' not in msg  # send-keys が途中で確定しないよう 1 行に収める

    def test_missing_optional_fields_render_as_unknown(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)
        w.refresh_owned_projects()
        w.report_bridge()
        msg = queued(w)[0]
        assert 'task_id=unknown' in msg and 'git_head=unknown' in msg

    def test_blocked_report_gets_inbox_prefix(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, status='blocked')
        w.refresh_owned_projects()
        w.report_bridge()
        assert w.tmux.sent == []  # SQUAD-220: blocked も queue へ (critical, fallback 以外は直送しない)
        events = w.nq.unacked()
        assert len(events) == 1
        assert events[0]['priority'] == 'critical'
        assert events[0]['message'].startswith('[INBOX]')

    def test_unowned_project_report_ignored(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='othersess')  # 別セッション担当
        write_report(d)
        w.refresh_owned_projects()
        w.report_bridge()
        assert w.tmux.sent == []
        assert w.nq.unacked() == []

    def test_default_owner_covers_unmarked_project(self, tmp_path: Path) -> None:
        queue = tmp_path / 'queue'
        cfg = Config(
            session='ros-agents', default_owner='ros-agents', queue_dir=queue, interval=1, notify_queue_enabled=True
        )
        w = Watcher(cfg=cfg, tmux=FakeTmux('ros-agents'))
        w.sleep = lambda _s: None
        d = make_project(queue, 'pj')  # マーカー無し → default owner が担当
        write_report(d)
        w.refresh_owned_projects()
        w.report_bridge()
        assert w.tmux.sent == []
        assert len(queued(w)) == 1

    def test_same_id_in_two_projects_both_notified(self, watcher: tuple[Watcher, Path]) -> None:
        """配達キーは (project, report_id)。project が違えば独立して通知される."""
        w, queue = watcher
        for name in ('pj_a', 'pj_b'):
            write_report(make_project(queue, name, session='testsess'))
        w.refresh_owned_projects()
        w.report_bridge()
        assert len(queued(w)) == 2

    def test_reissued_report_with_new_id_is_notified_again(self, watcher: tuple[Watcher, Path]) -> None:
        """同じ path でも新しい報告 (新 ID) なら改めて通知される."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)
        w.refresh_owned_projects()
        w.report_bridge()
        write_report(d, report_id=ID2)
        w.report_bridge()
        assert len(queued(w)) == 2

    def test_moved_report_with_same_id_is_not_renotified(self, watcher: tuple[Watcher, Path]) -> None:
        """Archive から戻す/コピーしても (mtime が変わっても) 同じ ID なら再通知しない."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        p = write_report(d)
        w.refresh_owned_projects()
        w.report_bridge()
        p.rename(d / 'reports' / 'worker2_report.yaml')  # path も mtime 順序も変わる
        w.report_bridge()
        assert len(queued(w)) == 1

    @staticmethod
    def _break_enqueue(w: Watcher, monkeypatch: pytest.MonkeyPatch) -> None:
        """Queue 書込み失敗 (disk full 等) をシミュレートする (SQUAD-220: 直送失敗の代わり)."""

        def _boom(**_kw: object) -> None:
            raise OSError('simulated queue write failure')

        monkeypatch.setattr(w.nq, 'enqueue', _boom)

    def test_failed_send_is_retried_after_backoff(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)
        self._break_enqueue(w, monkeypatch)
        w.refresh_owned_projects()
        w.report_bridge()
        assert queued(w) == []

        monkeypatch.undo()
        w.report_bridge()
        assert queued(w) == []  # backoff 中はすぐには再送しない

        later = time.time() + BACKOFF_SECONDS[0] + 1
        monkeypatch.setattr(time, 'time', lambda: later)
        w.report_bridge()
        assert len(queued(w)) == 1
        assert 'attempt=2' in queued(w)[0]  # 再送だと Dispatcher に分かる

    def test_send_failure_never_gives_up(self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch) -> None:
        """試行回数の上限は無い。長時間の障害後でも 30 分 cap で鳴り続ける."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)
        w.refresh_owned_projects()
        self._break_enqueue(w, monkeypatch)
        now = time.time()
        for i in range(8):
            monkeypatch.setattr(time, 'time', lambda now=now: now)
            w.report_bridge()
            now += BACKOFF_SECONDS[min(i, len(BACKOFF_SECONDS) - 1)] + 1
        monkeypatch.undo()
        monkeypatch.setattr(time, 'time', lambda now=now: now)
        w.report_bridge()
        assert len(queued(w)) == 1  # 諦めずに届く

    def test_ownership_switch_does_not_renotify_delivered(self, tmp_path: Path) -> None:
        """A(testsess) が配達済みにした report を、担当が B(othersess) へ移っても再通知しない."""
        queue = tmp_path / 'queue'
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)

        cfg_a = Config(
            session='testsess', default_owner='none', queue_dir=queue, interval=1, notify_queue_enabled=True
        )
        w_a = Watcher(cfg=cfg_a, tmux=FakeTmux('testsess'))
        w_a.sleep = lambda _s: None
        w_a.refresh_owned_projects()
        w_a.report_bridge()
        assert len(queued(w_a)) == 1

        (d / '.squad_session').write_text('othersess\n')
        cfg_b = Config(
            session='othersess', default_owner='none', queue_dir=queue, interval=1, notify_queue_enabled=True
        )
        w_b = Watcher(cfg=cfg_b, tmux=FakeTmux('othersess'))
        w_b.sleep = lambda _s: None
        w_b.refresh_owned_projects()
        w_b.report_bridge()
        assert queued(w_b) == []  # 共有 ledger で既に配達済みと分かる

    def test_two_watchers_same_project_deliver_once(self, tmp_path: Path) -> None:
        """同じ project を 2 watcher が同時に走査しても通知は 1 回 (lease による排他)."""
        queue = tmp_path / 'queue'
        d = make_project(queue, 'pj')
        write_report(d)
        ws = []
        for sess in ('a', 'b'):
            cfg = Config(session=sess, default_owner=sess, queue_dir=queue, interval=1, notify_queue_enabled=True)
            w = Watcher(cfg=cfg, tmux=FakeTmux(sess))
            w.sleep = lambda _s: None
            w.refresh_owned_projects()
            ws.append(w)
        for w in ws:
            w.report_bridge()
        assert sum(len(queued(w)) for w in ws) == 1

    def test_report_renotified_once_after_ledger_loss(self, watcher: tuple[Watcher, Path]) -> None:
        """DB を失っても沈黙しない。未 ack のまま同じ dedupe_key の event に merge され、消えない."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)
        w.refresh_owned_projects()
        w.report_bridge()
        assert len(queued(w)) == 1
        w.ledger.path.unlink()
        w.report_bridge()
        assert len(queued(w)) == 1
        assert w.nq.unacked()[0]['attempts'] == 2  # merge されて可視のまま (消えない)
        w.report_bridge()
        assert len(queued(w)) == 1
        assert w.nq.unacked()[0]['attempts'] == 2  # DB が残っていれば再送しない


class TestInvalidReport:
    """report_id が無い / 壊れた report を握り潰さない (fail-open)."""

    def test_missing_report_id_is_notified_as_invalid(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, report_id=None)
        w.refresh_owned_projects()
        w.report_bridge()
        msgs = queued(w, '[REPORT-INVALID')
        assert len(msgs) == 1
        assert 'report_id 欠落' in msgs[0]
        assert 'content_sha256=' in msgs[0]
        assert 'worker1_report.yaml' in msgs[0]

    def test_non_uuid_report_id_is_notified_as_invalid(self, watcher: tuple[Watcher, Path]) -> None:
        """'TBD' 等を通すと、その値の report が以後すべて握り潰される."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, report_id='TBD')
        w.refresh_owned_projects()
        w.report_bridge()
        assert len(queued(w, '[REPORT-INVALID')) == 1

    def test_unparsable_report_is_notified_as_invalid(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'reports' / 'worker1_report.yaml').write_bytes(b'\xff\xfe not utf-8')
        w.refresh_owned_projects()
        w.report_bridge()
        assert len(queued(w, '[REPORT-INVALID')) == 1

    def test_invalid_report_not_repeated_while_unchanged(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, report_id=None)
        w.refresh_owned_projects()
        w.report_bridge()
        w.report_bridge()
        assert len(queued(w, '[REPORT-INVALID')) == 1

    def test_fixed_report_is_notified_normally(self, watcher: tuple[Watcher, Path]) -> None:
        """Schema 準拠で再出力させたら、今度はちゃんと通知される (直しても黙らない)."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, report_id=None)
        w.refresh_owned_projects()
        w.report_bridge()
        write_report(d)  # report_id を付けて再出力
        w.report_bridge()
        assert len(queued(w)) == 1

    def test_same_content_invalid_reports_at_different_paths_both_notified(
        self, watcher: tuple[Watcher, Path]
    ) -> None:
        """F2 回帰: 別 worker が偶然同じ内容 (report_id 欠落) の report を書いても両方通知される.

        配達キーが内容ハッシュだけだと、同じ project 内で同一 bytes の別ファイルが
        キーを共有し、先に claim された方だけが delivered になって 2 件目が握り潰される。
        """
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, name='worker1_report.yaml', report_id=None)
        write_report(d, name='worker2_report.yaml', report_id=None)  # worker1 と同一 bytes
        w.refresh_owned_projects()
        w.report_bridge()
        msgs = queued(w, '[REPORT-INVALID')
        assert len(msgs) == 2
        assert any('worker1_report.yaml' in m for m in msgs)
        assert any('worker2_report.yaml' in m for m in msgs)


class TestStallDetection:
    def test_pending_task_stall_notifies_after_n_cycles(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T1\n')
        w.cfg.stall_cycles = 2
        w.refresh_owned_projects()
        w.tmux.captures[f'{w.cfg.session}:w1'] = ['idle screen']
        w.check_workers()  # 1回目: hash 初期化 (stall=0)
        assert w.tmux.sent == []
        w.check_workers()  # 2回目: 無変化を検知 (stall=1, まだ閾値未満)
        assert w.tmux.sent == []
        w.check_workers()  # 3回目: stall=2 で閾値到達
        assert w.tmux.sent == []  # SQUAD-220: stall は低優先度で queue のみ (Pane 直送しない)
        events = [e for e in w.nq.unacked() if e['priority'] == 'low']
        assert any('約' in e['message'] and '停止' in e['message'] for e in events)

    def test_completed_task_does_not_stall(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T1\n')
        (d / 'reports' / 'worker1_report.yaml').write_text('status: completed\n')

        report = d / 'reports' / 'worker1_report.yaml'
        report.touch()  # report の方が新しい mtime にする
        w.cfg.stall_cycles = 1
        w.refresh_owned_projects()
        w.check_workers()
        assert w.tmux.sent == []

    def test_approval_prompt_auto_answered(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T1\n')
        w.refresh_owned_projects()
        w.tmux.captures[f'{w.cfg.session}:w1'] = ['Do you want to proceed? (y/n)']
        w.check_workers()
        assert (f'{w.cfg.session}:w1', 'y') in w.tmux.sent
        assert (f'{w.cfg.session}:w1', 'Enter') in w.tmux.sent

    @pytest.mark.parametrize('cmd', ['rm -rf build', 'rm -f -r build', 'git stash pop'])
    def test_dangerous_approval_is_held_not_answered(self, watcher: tuple[Watcher, Path], cmd: str) -> None:
        """#54: 危険操作の承認プロンプトには y/Enter を送らず、critical で 1 回だけ上げる.

        フラグを分けた rm -f -r も保留する (settings.base.json の deny と揃える。ADR 0010)。
        """
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T1\n')
        w.cfg.stall_cycles = 1
        w.refresh_owned_projects()
        w.tmux.captures[f'{w.cfg.session}:w1'] = [f'Bash({cmd})\nDo you want to proceed?\n1. Yes']
        for _ in range(3):
            w.check_workers()
        assert w.tmux.sent == []
        held = [e for e in w.nq.unacked() if '[APPROVAL-HOLD' in e['message']]
        assert len(held) == 1
        assert held[0]['priority'] == 'critical'
        assert cmd in held[0]['message']
        assert not [e for e in w.nq.unacked() if '停止' in e['message']]  # 保留中は停止通報しない

    def test_same_dangerous_prompt_on_next_task_is_held_again(self, watcher: tuple[Watcher, Path]) -> None:
        """Codex review: 次の task が同じ画面で止まっても、前の task の保留と見なして黙らない."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        task = d / 'tasks' / 'worker1.yaml'
        task.write_text('task_id: T1\n')
        os.utime(task, (100, 100))
        w.refresh_owned_projects()
        w.tmux.captures[f'{w.cfg.session}:w1'] = ['Bash(rm -rf build)\nDo you want to proceed?\n1. Yes']
        w.check_workers()
        report = write_report(d)
        os.utime(report, (200, 200))
        task.write_text('task_id: T2\n')
        os.utime(task, (300, 300))
        w.check_workers()
        held = [e['message'] for e in w.nq.unacked() if '[APPROVAL-HOLD' in e['message']]
        assert any('task_id=T1' in m for m in held)
        assert any('task_id=T2' in m for m in held)

    def test_custom_deny_pattern_overrides_default(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T1\n')
        w.cfg.approval_deny = r'kubectl\s+delete'
        w2 = Watcher(cfg=w.cfg, tmux=w.tmux)
        w2.sleep = lambda _s: None
        w2.refresh_owned_projects()
        w.tmux.captures[f'{w.cfg.session}:w1'] = ['Bash(rm -rf build)\nDo you want to proceed? (y/n)']
        w2.check_workers()
        assert (f'{w.cfg.session}:w1', 'y') in w.tmux.sent

    def test_missing_pane_skipped_without_stall(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / 'worker4.yaml').write_text('task_id: T1\n')  # W4 pane 無し想定
        w.tmux.panes.discard(f'{w.cfg.session}:w4')
        w.cfg.stall_cycles = 1
        w.refresh_owned_projects()
        w.check_workers()
        assert w.tmux.sent == []

    def test_notification_hook_with_permission_prompt_warns_waiting(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """SQUAD-271: hook=Notification は permission prompt 待ちでも発火するため「完了しています」と誤読させない.

        check_workers() の stall 判定用 capture は prompt 無しの画面を返し続け、
        _notify_stall() 内部の独立 capture だけが直前に prompt へ変わった状態を
        模す (FakeTmux.captures は残り1件になるまで先頭から消費するキュー)。
        """
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T1\n')
        w.cfg.stall_cycles = 1
        monkeypatch.setattr(Watcher, '_recent_hook_event', staticmethod(lambda n: 'Notification'))
        pane = f'{w.cfg.session}:w1'
        w.tmux.captures[pane] = ['idle screen', 'idle screen', 'Do you want to proceed? (y/n)']
        w.refresh_owned_projects()
        w.check_workers()  # 1回目: hash 初期化
        w.check_workers()  # 2回目: stall 閾値到達 -> _notify_stall が独自に prompt を検知
        events = [e for e in w.nq.unacked() if e['priority'] == 'low']
        assert len(events) == 1
        assert '完了' not in events[0]['message']
        assert '応答待ち' in events[0]['message']

    def test_notification_hook_without_prompt_keeps_completed_wording(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """回帰防止: prompt 文言が無い Notification は従来どおり「完了」文言のまま."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T1\n')
        w.cfg.stall_cycles = 1
        monkeypatch.setattr(Watcher, '_recent_hook_event', staticmethod(lambda n: 'Notification'))
        pane = f'{w.cfg.session}:w1'
        w.tmux.captures[pane] = ['idle screen, nothing to see']
        w.refresh_owned_projects()
        w.check_workers()  # 1回目: hash 初期化
        w.check_workers()  # 2回目: stall 閾値到達
        events = [e for e in w.nq.unacked() if e['priority'] == 'low']
        assert len(events) == 1
        assert '完了' in events[0]['message']
        assert 'hook=Notification' in events[0]['message']


class TestArchivedReportReconciliation:
    """Step 6: 完了済み task YAML が tasks/archive へ退避されず残っていても誤警報を出さない."""

    @staticmethod
    def _archive_delivered_report(w: Watcher, d: Path, n: int, task_id: str) -> None:
        archive = d / 'reports' / 'archive'
        archive.mkdir(parents=True, exist_ok=True)
        p = archive / f'worker{n}_report_{task_id}.yaml'
        p.write_text(f'report_id: "{ID1}"\nstatus: completed\ntask_id: {task_id}\n')
        sha, meta, err = report_identity(p.read_bytes())
        report_id, invalid = delivery_key(meta, sha, err, str(p))
        assert not invalid
        c = w.ledger.claim(d.name, report_id, str(p), sha)
        assert w.ledger.commit(d.name, report_id, c.token)

    def test_stall_suppressed_when_archived_report_is_delivered(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T1\n')
        self._archive_delivered_report(w, d, 1, 'T1')
        w.cfg.stall_cycles = 1
        w.refresh_owned_projects()
        w.tmux.captures[f'{w.cfg.session}:w1'] = ['idle screen']
        w.check_workers()
        assert w.tmux.sent == []
        assert w.nq.unacked() == []  # queue にも積まれない (stall 対象外)

    def test_stall_still_fires_when_archived_report_task_id_mismatches(self, watcher: tuple[Watcher, Path]) -> None:
        """Archive された report が別 task_id なら、本当の停止を見逃さない."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T2\n')  # 現在の task は T2
        self._archive_delivered_report(w, d, 1, 'T1')  # archive にあるのは T1 の report
        w.cfg.stall_cycles = 1
        w.refresh_owned_projects()
        w.tmux.captures[f'{w.cfg.session}:w1'] = ['idle screen']
        w.check_workers()  # 1回目: hash 初期化
        w.check_workers()  # 2回目: 無変化を検知して stall=1 で閾値到達
        events = [e for e in w.nq.unacked() if e['priority'] == 'low']
        assert any('停止' in e['message'] for e in events)

    def test_stall_still_fires_when_no_archived_report_exists(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T1\n')
        w.cfg.stall_cycles = 1
        w.refresh_owned_projects()
        w.tmux.captures[f'{w.cfg.session}:w1'] = ['idle screen']
        w.check_workers()  # 1回目: hash 初期化
        w.check_workers()  # 2回目: 無変化を検知して stall=1 で閾値到達
        events = [e for e in w.nq.unacked() if e['priority'] == 'low']
        assert any('停止' in e['message'] for e in events)


class TestDiscovery:
    def test_no_discovery_yaml_is_noop(self, watcher: tuple[Watcher, Path], capsys: pytest.CaptureFixture) -> None:
        w, queue = watcher
        make_project(queue, 'pj', session='testsess')
        w.refresh_owned_projects()
        w.run_discovery()
        out = capsys.readouterr().out
        assert '設定なし' in out

    def test_baseline_run_seeds_without_notifying(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'discovery.yaml').write_text('repo: /tmp/x\ntodo_paths: src\nsources: todo\n')
        w.refresh_owned_projects()
        w.run_discovery()
        assert w.tmux.sent == []
        assert w.cfg.seen_file.exists()

    def test_todo_discovery_writes_inbox(self, tmp_path: Path, watcher: tuple[Watcher, Path]) -> None:
        """Baseline は黙って既知化し、その後に増えた TODO 行だけが inbox に載る."""
        w, queue = watcher
        repo = tmp_path / 'repo'
        (repo / 'src').mkdir(parents=True)
        (repo / 'src' / 'a.py').write_text('# TODO: fix this\nprint(1)\n')
        d = make_project(queue, 'pj', session='testsess')
        (d / 'discovery.yaml').write_text(f'repo: {repo}\ntodo_paths: src\nsources: todo\n')
        w.refresh_owned_projects()
        w.run_discovery()  # 1 回目 = baseline (既知化のみ、通知なし)
        assert w.cfg.inbox_file.exists()
        assert 'TODO: fix this' not in w.cfg.inbox_file.read_text()
        w.run_discovery()  # 2 回目: 候補は既知化済みなので再追記されない
        assert 'TODO: fix this' not in w.cfg.inbox_file.read_text()
        if shutil.which('cksum'):
            # 永続 key は旧 watch.sh (cksum) と同一でなければならない (F3)
            expected = f'pj:todo:{cksum_key(f"{repo / 'src' / 'a.py'}|# TODO: fix this")}'
            assert expected in w.cfg.seen_file.read_text().split()

        (repo / 'src' / 'b.py').write_text('# TODO: brand new\n')
        w.run_discovery()
        assert 'TODO: brand new' in w.cfg.inbox_file.read_text()
        assert w.tmux.sent == []  # SQUAD-220: discovery は低優先度で queue のみ (Pane 直送しない)
        assert any('DISCOVERY' in e['message'] for e in w.nq.unacked())

    @pytest.mark.skipif(shutil.which('cksum') is None, reason='coreutils cksum が無い')
    def test_todo_dedup_key_stays_posix_cksum_compatible(self, tmp_path: Path, watcher: tuple[Watcher, Path]) -> None:
        """旧 watch.sh (cksum) が書いた .discovery_seen を引き継いでも再通知しない (F3)."""
        w, queue = watcher
        repo = tmp_path / 'repo'
        (repo / 'src').mkdir(parents=True)
        todo = '# TODO: fix this'
        (repo / 'src' / 'a.py').write_text(f'{todo}\nprint(1)\n')
        d = make_project(queue, 'pj', session='testsess')
        (d / 'discovery.yaml').write_text(f'repo: {repo}\ntodo_paths: src\nsources: todo\n')
        queue.mkdir(parents=True, exist_ok=True)
        legacy_key = f'pj:todo:{cksum_key(f"{repo / 'src' / 'a.py'}|{todo}")}'
        w.cfg.seen_file.write_text(legacy_key + '\n')  # 旧形式の seen file を引き継いだ状態

        w.refresh_owned_projects()
        w.run_discovery()  # baseline ではない (seen file が既にある)
        assert 'TODO: fix this' not in w.cfg.inbox_file.read_text()
        assert not any('DISCOVERY' in m for _, m in w.tmux.sent)

    def test_disabled_discovery_skipped(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'discovery.yaml').write_text('enabled: false\nrepo: /tmp/x\n')
        w.refresh_owned_projects()
        w.run_discovery()
        assert not w.cfg.inbox_file.exists() or w.cfg.inbox_file.read_text().count('- [ ]') == 0


class TestSessionMarkerFiltering:
    def test_refresh_owned_only_matches_session(self, tmp_path: Path) -> None:
        queue = tmp_path / 'queue'
        make_project(queue, 'mine', session='testsess')
        make_project(queue, 'theirs', session='othersess')
        cfg = Config(session='testsess', default_owner='none', queue_dir=queue, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.refresh_owned_projects()
        assert [p.name for p in w.owned] == ['mine']

    def test_unmarked_project_falls_back_to_default_owner(self, tmp_path: Path) -> None:
        queue = tmp_path / 'queue'
        make_project(queue, 'pj')  # マーカー無し
        cfg = Config(session='ros-agents', default_owner='ros-agents', queue_dir=queue, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('ros-agents'))
        w.refresh_owned_projects()
        assert [p.name for p in w.owned] == ['pj']


class TestZeroOwnedWarning:
    """SQUAD-210/212: 担当 project 0 件の起動を可視化する (ログ + Dispatcher 通知)."""

    def test_warns_when_no_project_owned(self, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
        queue = tmp_path / 'queue'
        make_project(queue, 'theirs', session='othersess')
        cfg = Config(session='testsess', default_owner='none', queue_dir=queue, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        w.warn_missing_markers()
        out = capsys.readouterr().out
        assert '[WARN]' in out and 'no projects owned' in out
        assert w.owned == []

    def test_no_warning_when_project_owned(self, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
        queue = tmp_path / 'queue'
        make_project(queue, 'mine', session='testsess')
        cfg = Config(session='testsess', default_owner='none', queue_dir=queue, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        w.warn_missing_markers()
        out = capsys.readouterr().out
        assert 'no projects owned' not in out
        assert [p.name for p in w.owned] == ['mine']

    def test_zero_owned_warning_reaches_dispatcher_pane(self, tmp_path: Path) -> None:
        """PR #28 cross-review blocking 3: print だけでなく notify_dispatcher() で届く."""
        queue = tmp_path / 'queue'
        make_project(queue, 'theirs', session='othersess')
        cfg = Config(session='testsess', default_owner='none', queue_dir=queue, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        w.warn_missing_markers()
        assert any('no projects owned' in m for _, m in w.tmux.sent)

    def test_no_dispatcher_notify_when_project_owned(self, tmp_path: Path) -> None:
        queue = tmp_path / 'queue'
        make_project(queue, 'mine', session='testsess')
        cfg = Config(session='testsess', default_owner='none', queue_dir=queue, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        w.warn_missing_markers()
        assert w.tmux.sent == []


class TestOwnershipChange:
    """SQUAD-216: 担当変更時の seed は全廃した (握り潰す窓を作らない)."""

    def test_seed_helpers_are_gone(self) -> None:
        import watchd as watchd_module

        assert not hasattr(Watcher, '_seed_newly_owned')
        assert not hasattr(watchd_module, '_now_mtime_str')

    def test_preexisting_report_is_notified_once_after_ownership_gained(self, tmp_path: Path) -> None:
        """担当変更前から存在した report は 1 回だけ通知される (永久沈黙より重複を選ぶ)."""
        queue = tmp_path / 'queue'
        d = make_project(queue, 'pj', session='othersess')
        write_report(d)
        cfg = Config(session='testsess', default_owner='none', queue_dir=queue, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        w.warn_missing_markers()  # 初回計算: pj は othersess 担当なのでまだ owned でない
        assert w.owned == []

        (d / '.squad_session').write_text('testsess\n')  # 担当変更
        w.refresh_owned_projects()
        assert [p.name for p in w.owned] == ['pj']
        w.report_bridge()
        assert len(queued(w)) == 1
        w.report_bridge()
        assert len(queued(w)) == 1  # 2 回目以降は ledger が抑止する

    def test_report_arriving_between_marker_change_and_refresh_is_not_swallowed(self, tmp_path: Path) -> None:
        """PR #28 blocking 1/2 の回帰: 担当変更〜watcher が気付くまでに届いた report を握り潰さない.

        旧実装は refresh_owned_projects() の冒頭で cutoff を取り、それより古い mtime の
        report を「担当変更前から在ったもの」とみなして配達済みへ seed していた。この窓に
        書かれた report は mtime が cutoff より前になるため永久に通知されなかった。
        seed 自体を廃したので、この順序でも通常どおり通知される。
        """
        queue = tmp_path / 'queue'
        d = make_project(queue, 'pj', session='othersess')
        cfg = Config(session='testsess', default_owner='none', queue_dir=queue, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        w.warn_missing_markers()
        assert w.owned == []

        (d / '.squad_session').write_text('testsess\n')  # 1. 担当が移る
        write_report(d)  # 2. watcher が気付く前に worker が report を書く
        w.refresh_owned_projects()  # 3. watcher がここで初めて担当を検出する
        assert [p.name for p in w.owned] == ['pj']

        w.report_bridge()
        assert len(queued(w)) == 1  # 飲み込まれず通知される

    def test_report_written_after_ownership_change_is_notified(self, tmp_path: Path) -> None:
        queue = tmp_path / 'queue'
        d = make_project(queue, 'pj', session='othersess')
        cfg = Config(session='testsess', default_owner='none', queue_dir=queue, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        w.warn_missing_markers()
        assert w.owned == []

        (d / '.squad_session').write_text('testsess\n')
        w.refresh_owned_projects()
        write_report(d)  # 担当変更後に新規作成
        w.report_bridge()
        assert len(queued(w)) == 1

    def test_default_owner_fallback_ownership_gain_notifies_once(self, tmp_path: Path) -> None:
        """マーカー無し (default_owner フォールバック) で owned になった場合も同じ."""
        queue = tmp_path / 'queue'
        d = make_project(queue, 'pj', session='othersess')
        write_report(d)
        cfg = Config(session='testsess', default_owner='testsess', queue_dir=queue, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        w.warn_missing_markers()
        assert w.owned == []

        (d / '.squad_session').unlink()  # マーカー削除 -> default_owner (testsess) が担当
        w.refresh_owned_projects()
        w.report_bridge()
        assert len(queued(w)) == 1


class TestLedgerPrepare:
    def _watcher(self, queue: Path) -> Watcher:
        cfg = Config(session='testsess', default_owner='testsess', queue_dir=queue, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        return w

    def test_legacy_text_ledger_migrates_to_empty_table(self, tmp_path: Path) -> None:
        """旧行は delivered へ推測変換しない (変換すると未配達 report を沈黙させ得る)."""
        queue = tmp_path / 'queue'
        queue.mkdir()
        (queue / '.report_ledger').write_text('100.5\t0\t/some/report.yaml\n')
        w = self._watcher(queue)
        w.prepare_ledger()
        assert w.ledger.is_sqlite()
        assert w.ledger.claim('pj', ID1, '/some/report.yaml', 'a' * 64).ok

    def test_migration_is_announced_to_dispatcher(self, tmp_path: Path) -> None:
        """移行で再通知が起きることを Dispatcher が「異常」と誤解しないよう伝える."""
        queue = tmp_path / 'queue'
        queue.mkdir()
        (queue / '.report_ledger').write_text('100.5\t0\t/some/report.yaml\n')
        w = self._watcher(queue)
        w.prepare_ledger()
        assert any('[LEDGER]' in m for _, m in w.tmux.sent)

    def test_legacy_sqlite_schema_migrates_to_empty_table(self, tmp_path: Path) -> None:
        import sqlite3

        queue = tmp_path / 'queue'
        queue.mkdir()
        conn = sqlite3.connect(queue / '.report_ledger.db')
        conn.execute('CREATE TABLE reports (path TEXT PRIMARY KEY, mtime TEXT NOT NULL, lease TEXT NOT NULL)')
        conn.commit()
        conn.close()
        w = self._watcher(queue)
        w.prepare_ledger()
        assert any('[LEDGER]' in m for _, m in w.tmux.sent)
        assert w.ledger.claim('pj', ID1, '/some/report.yaml', 'a' * 64).ok

    def test_prepare_ledger_keeps_existing_new_schema_db(self, tmp_path: Path) -> None:
        queue = tmp_path / 'queue'
        queue.mkdir()
        w = self._watcher(queue)
        c = w.ledger.claim('pj', ID1, '/some/report.yaml', 'a' * 64)
        w.ledger.commit('pj', ID1, c.token)
        w.prepare_ledger()
        assert not w.ledger.claim('pj', ID1, '/some/report.yaml', 'a' * 64).ok  # 記録が消えていない
        assert w.tmux.sent == []  # 移行していないので通知もしない

    def test_prepare_ledger_does_not_seed_existing_reports(self, tmp_path: Path) -> None:
        """F1 回帰: ledger が無い状態からの一括登録 (baseline seed) は行わない.

        新規導入と DB 消失/再作成は「ledger が存在しない」という観測だけでは区別できない。
        区別せずに既存 report を delivered へ登録すると、DB 消失時にまだ配達していない
        report まで沈黙させてしまう。導入直後は一斉通知になる方を受け入れる。
        """
        queue = tmp_path / 'queue'
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)
        w = self._watcher(queue)
        w.prepare_ledger()
        w.refresh_owned_projects()
        w.report_bridge()
        assert len(queued(w)) == 1  # 沈黙せず通知される

    def test_prepare_ledger_does_not_create_ledger_file_by_itself(self, tmp_path: Path) -> None:
        """Seed が無いので、report が無ければ prepare_ledger() だけでは ledger を作らない."""
        queue = tmp_path / 'queue'
        queue.mkdir()
        w = self._watcher(queue)
        w.prepare_ledger()
        assert not w.ledger.exists()

    def test_ledger_lost_between_cycles_renotifies_once(self, tmp_path: Path) -> None:
        """DB 消失からの再作成でも、未配達 report を沈黙させない (F1 の核心)."""
        queue = tmp_path / 'queue'
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)
        w = self._watcher(queue)
        w.refresh_owned_projects()
        w.report_bridge()
        assert len(queued(w)) == 1

        w.ledger.path.unlink()  # DB 消失
        w.prepare_ledger()  # 再作成 (migrate() は旧 schema が無いので no-op)
        write_report(d, name='worker2_report.yaml', report_id=ID2)  # 消失中に届いた新規 report
        w.report_bridge()
        # worker1 (DB 消失で未配達扱いに戻るが、未 ack の同一 event に merge され消えない) +
        # worker2 (新規 report_id、別 event) で計 2 件。
        assert len(queued(w)) == 2
        assert any(e['attempts'] == 2 for e in w.nq.unacked())  # worker1 側が merge されたことの確認


class TestCriticalFallbackViaCycle:
    """cycle() 経由での唯一の Pane 直送経路 (未 ack critical の age-based fallback)."""

    def test_no_fallback_immediately_after_blocked_report(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, status='blocked')
        w.cycle()
        assert w.tmux.sent == []  # 閾値未満なので Pane へは何も送らない

    def test_fallback_fires_once_unacked_critical_exceeds_threshold(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        w, queue = watcher
        w.cfg.critical_fallback_seconds = 300
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, status='blocked')
        base = time.time()
        monkeypatch.setattr(time, 'time', lambda: base)
        w.cycle()
        assert w.tmux.sent == []

        monkeypatch.setattr(time, 'time', lambda: base + 301)
        w.cycle()
        assert any('[QUEUE]' in m and 'critical' in m for _, m in w.tmux.sent)

    def test_fallback_does_not_fire_again_before_backoff(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        w, queue = watcher
        w.cfg.critical_fallback_seconds = 300
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, status='blocked')
        base = time.time()
        monkeypatch.setattr(time, 'time', lambda: base)
        w.cycle()
        monkeypatch.setattr(time, 'time', lambda: base + 301)
        w.cycle()
        sent_after_first_fallback = len(w.tmux.sent)
        assert sent_after_first_fallback > 0

        monkeypatch.setattr(time, 'time', lambda: base + 301 + 60)
        w.cycle()
        assert len(w.tmux.sent) == sent_after_first_fallback  # backoff 中は追加送信しない

    def test_health_json_reflects_unacked_critical(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, status='blocked')
        w.refresh_owned_projects()
        w.cycle()
        health = w.nq.read_health()
        assert health['unacked_critical'] == 1
        assert health['queue_write_ok'] is True


class TestNormalReportNeverSilent:
    """SQUAD-226 critical 2: Dispatcher が pull しなくても normal report は最終的に届く."""

    def test_normal_report_reaches_pane_without_any_pull(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)  # status: completed = priority normal
        base = time.time()
        monkeypatch.setattr(time, 'time', lambda: base)
        w.cycle()
        assert w.tmux.sent == []  # 直後は queue のみ (従来どおり静か)

        # 誰も pull / ack しないまま normal の閾値を越えると Pane 0 へ 1 行出る
        monkeypatch.setattr(time, 'time', lambda: base + w.cfg.normal_fallback_seconds + 1)
        w.cycle()
        assert any('[QUEUE]' in m and 'normal' in m for _, m in w.tmux.sent)

    def test_low_priority_stall_also_escalates_eventually(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        w, _ = watcher
        base = time.time()
        monkeypatch.setattr(time, 'time', lambda: base)
        w.nq.enqueue(project='pj', source='stall', priority='low', message='stalled', dedupe_key='k')
        monkeypatch.setattr(time, 'time', lambda: base + w.cfg.low_fallback_seconds + 1)
        w.cycle()
        assert any('[QUEUE]' in m for _, m in w.tmux.sent)


class TestCorruptQueueViaCycle:
    """SQUAD-226 critical 1: 破損 queue でも未確認通知を消さず、必ず Pane へ鳴らす."""

    def test_corrupt_queue_does_not_swallow_report_and_alerts(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, status='blocked')
        w.cycle()
        before = w.nq.events_path.read_text()

        w.nq.events_path.write_text('{corrupt')
        write_report(d, name='worker2_report.yaml', report_id=ID2)
        w.cycle()

        assert w.nq.events_path.read_text() == '{corrupt'  # 上書きして既存 event を消していない
        assert any('[QUEUE-ERROR]' in m for _, m in w.tmux.sent)  # 別経路で必ず可視化
        health = w.nq.read_health()
        assert health['queue_readable'] is False
        # 破損サイクルの health が queue_write_ok: true のまま健全に見えないこと
        # (unacked_* が欠落するのに write_ok が true だと `squad notify pull` の
        # health 表示だけが異常、という混線を防ぐ)。
        assert health['queue_write_ok'] is False

        # 破損ファイルを復旧すれば元の critical はそのまま生きている
        w.nq.events_path.write_text(before)
        assert len(w.nq.unacked()) == 1

    def test_report_is_redelivered_after_queue_recovers(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """破損中に取りこぼした report は ledger の再試行で再配達される (永久消失しない)."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        w.nq.dir.mkdir(parents=True, exist_ok=True)
        w.nq.events_path.write_text('{corrupt')
        write_report(d)
        w.refresh_owned_projects()
        w.report_bridge()

        w.nq.events_path.unlink()  # queue を復旧 (空から作り直し)
        later = time.time() + BACKOFF_SECONDS[0] + 1
        monkeypatch.setattr(time, 'time', lambda: later)
        w.report_bridge()
        assert len(queued(w)) == 1


class TestRunSeedsGcTimer:
    """run() 起動時に last_gc を起動時刻で seed し、初サイクルの無条件 GC を防ぐ.

    worktree が 30 件ほどある環境で初 cycle() が git fetch/判定を数十回連続実行し
    ループを ≈50s ブロックした実測 (squad 実環境) の回帰。boot_delay は
    monkeypatch する既存テストがあるため sleep 後の現在時刻を基にすること。
    """

    def test_run_seeds_last_gc_and_delays_first_gc(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        queue = tmp_path / 'queue'
        cfg = Config(
            session='testsess',
            default_owner='testsess',
            queue_dir=queue,
            interval=1,
            boot_delay=0,
            gc_interval=1800,
            discovery_interval=10**9,
        )
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        gc_calls: list[int] = []
        monkeypatch.setattr(w, 'gc_worktrees', lambda: gc_calls.append(1))
        loops = iter(range(3))

        def has_session() -> bool:
            return next(loops, -1) >= 0

        w.tmux.has_session = has_session
        w.run()
        assert gc_calls == []  # 初サイクル (gc_interval 未到来) で GC は走らない
        assert w.last_gc > 0


class TestRolloutFlag:
    """SQUAD-226: 既定は従来動作 (Pane 直送)、flag を立てたときだけ queue 経路."""

    def _legacy_watcher(self, tmp_path: Path) -> tuple[Watcher, Path]:
        queue = tmp_path / 'queue'
        cfg = Config(session='testsess', default_owner='none', queue_dir=queue, interval=1)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        return w, queue

    def test_default_is_direct_send(self, tmp_path: Path) -> None:
        assert Config(queue_dir=tmp_path).notify_queue_enabled is False

    def test_report_goes_straight_to_pane_when_flag_off(self, tmp_path: Path) -> None:
        w, queue = self._legacy_watcher(tmp_path)
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)
        w.refresh_owned_projects()
        w.report_bridge()
        assert len(notifications(w.tmux.sent)) == 1
        assert not w.nq.events_path.exists()  # queue には一切書かない

    def test_send_failure_still_retries_when_flag_off(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        w, queue = self._legacy_watcher(tmp_path)
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)
        w.refresh_owned_projects()
        w.tmux.fail_send = True
        w.report_bridge()
        assert notifications(w.tmux.sent) == []

        w.tmux.fail_send = False
        later = time.time() + BACKOFF_SECONDS[0] + 1
        monkeypatch.setattr(time, 'time', lambda: later)
        w.report_bridge()
        assert len(notifications(w.tmux.sent)) == 1

    def test_cycle_does_not_create_health_json_when_flag_off_and_dir_absent(self, tmp_path: Path) -> None:
        """SQUAD-230: 既定環境 (flag off かつ queue 未使用) では write_health を呼ばない.

        cross-review (SQUAD-229) blocking 指摘: _process_queue_fallbacks() は無条件のまま
        毎サイクル回るが、write_health() まで無条件だと未 opt-in 環境でも health.json が
        新規作成され続けてしまう。
        """
        w, _queue = self._legacy_watcher(tmp_path)
        assert not w.nq.dir.exists()
        w.cycle()
        assert not w.nq.health_path.exists()
        assert not w.nq.events_path.exists()


class TestFallbackSurvivesRollback:
    """SQUAD-228: queue 有効時の未 ack event は flag off (rollback) 後も沈黙しない.

    PR #29 事後 cross-review (SQUAD-227) の critical: flag off に戻すと
    _process_queue_fallbacks() が cycle() から呼ばれなくなり、flag on 時に
    enqueue 済みの未 ack event が永久に届かなくなっていた。
    """

    def _watcher(self, tmp_path: Path, *, enabled: bool) -> tuple[Watcher, Path]:
        queue = tmp_path / 'queue'
        cfg = Config(
            session='testsess', default_owner='none', queue_dir=queue, interval=1, notify_queue_enabled=enabled
        )
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        return w, queue

    def _rollback(self, w: Watcher, priority: str, monkeypatch: pytest.MonkeyPatch, threshold: int) -> None:
        w.nq.enqueue(
            project='pj', source='report', priority=priority, message=f'{priority} event', dedupe_key=priority
        )
        w.cfg.notify_queue_enabled = False  # rollback: flag off に戻す
        base = time.time()
        monkeypatch.setattr(time, 'time', lambda: base + threshold + 1)
        w.cycle()

    def test_unacked_normal_reaches_pane_after_flag_off(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        w, _ = self._watcher(tmp_path, enabled=True)
        self._rollback(w, 'normal', monkeypatch, w.cfg.normal_fallback_seconds)
        assert any('[QUEUE]' in m and 'normal' in m for _, m in w.tmux.sent)

    def test_unacked_low_reaches_pane_after_flag_off(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        w, _ = self._watcher(tmp_path, enabled=True)
        self._rollback(w, 'low', monkeypatch, w.cfg.low_fallback_seconds)
        assert any('[QUEUE]' in m and 'low' in m for _, m in w.tmux.sent)

    def test_unacked_critical_reaches_pane_after_flag_off(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        w, _ = self._watcher(tmp_path, enabled=True)
        self._rollback(w, 'critical', monkeypatch, w.cfg.critical_fallback_seconds)
        assert any('[QUEUE]' in m and 'critical' in m for _, m in w.tmux.sent)

    def test_new_reports_still_go_direct_when_flag_off(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Rollback 後の新規 report は従来どおり queue を経由せず直送される (既定挙動は不変)."""
        w, queue = self._watcher(tmp_path, enabled=True)
        w.cfg.notify_queue_enabled = False
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)
        w.refresh_owned_projects()
        w.report_bridge()
        assert len(notifications(w.tmux.sent)) == 1
        assert not w.nq.events_path.exists()  # 新規 report は queue に書かれない


class TestHealthIOFailureDoesNotSilenceCycle:
    """SQUAD-231/232: dir.exists()/write_health() の I/O 失敗で watcher を沈黙させない.

    PR #31 re-review blocking 指摘: PermissionError で cycle() 全体が例外終了すると、
    run() はそれを捕捉しないため watcher プロセスごと止まり、以後の fallback 通知も
    含めて恒久的に沈黙する。ここでは I/O 例外を注入しても cycle() が例外を伝播せず、
    直前の _process_queue_fallbacks() による fallback 通知が届くことを確認する。
    """

    def test_dir_exists_permission_error_does_not_abort_cycle(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queue = tmp_path / 'queue'
        cfg = Config(session='testsess', default_owner='none', queue_dir=queue, interval=1, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        w.nq.enqueue(project='pj', source='report', priority='critical', message='critical event', dedupe_key='k')
        w.cfg.notify_queue_enabled = False  # rollback: dir.exists() 経路を通す

        target_dir = w.nq.dir
        orig_exists = Path.exists

        def fake_exists(self: Path) -> bool:
            if self == target_dir:
                raise PermissionError(13, 'Permission denied')
            return orig_exists(self)

        monkeypatch.setattr(Path, 'exists', fake_exists)
        base = time.time()
        monkeypatch.setattr(time, 'time', lambda: base + w.cfg.critical_fallback_seconds + 1)

        w.cycle()  # 例外を投げずに戻ること

        assert any('[QUEUE]' in m and 'critical' in m for _, m in w.tmux.sent)  # fallback は継続する

    def test_write_health_permission_error_does_not_abort_cycle(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        queue = tmp_path / 'queue'
        cfg = Config(session='testsess', default_owner='none', queue_dir=queue, interval=1, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        w.nq.enqueue(project='pj', source='report', priority='critical', message='critical event', dedupe_key='k')

        def raise_permission_error(**_kwargs: object) -> None:
            raise PermissionError(13, 'Permission denied')

        monkeypatch.setattr(w.nq, 'write_health', raise_permission_error)
        base = time.time()
        monkeypatch.setattr(time, 'time', lambda: base + w.cfg.critical_fallback_seconds + 1)

        w.cycle()  # 例外を投げずに戻ること

        assert any('[QUEUE]' in m and 'critical' in m for _, m in w.tmux.sent)  # fallback は継続する
        out = capsys.readouterr().out
        assert '[WARN]' in out and 'health.json' in out  # 握り潰さずログに残す


class TestQueueStatPermissionErrorRealFilesystem:
    """SQUAD-234: 実 filesystem の mode 000 でも cycle() が継続し fallback が届くこと.

    SQUAD-232 の回帰テスト (TestHealthIOFailureDoesNotSilenceCycle) は
    Path.exists/write_health に mock で PermissionError を注入しており、実際の
    権限遮断 (queue/notifications 配下の stat) を再現できていなかった (W4 のレビューで
    実 filesystem 再現により反証済み)。ここでは os.chmod で実際に権限を落として確認する。
    """

    @pytest.mark.skipif(os.geteuid() == 0, reason='root では権限チェックが効かないため skip')
    def test_notifications_dir_mode_000_does_not_abort_cycle_and_fallback_reaches_pane(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queue = tmp_path / 'queue'
        cfg = Config(session='testsess', default_owner='none', queue_dir=queue, interval=1, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        w.nq.enqueue(project='pj', source='report', priority='critical', message='critical event', dedupe_key='k')

        notifications_dir = queue / 'notifications'
        base = time.time()
        monkeypatch.setattr(time, 'time', lambda: base + w.cfg.critical_fallback_seconds + 1)

        os.chmod(notifications_dir, 0o000)
        try:
            w.cycle()  # 例外を投げずに戻ること (PermissionError で watcher が恒久停止しない)
        finally:
            os.chmod(notifications_dir, 0o755)

        # events/ack が stat すら出来ないため「未 ack 不明 = 安全側」として QUEUE-ERROR が
        # Pane 0 へ実際に届くこと (fallback が silently スキップされていないこと)
        assert any('[QUEUE-ERROR]' in m for _, m in w.tmux.sent)

    @pytest.mark.skipif(os.geteuid() == 0, reason='root では権限チェックが効かないため skip')
    def test_notifications_dir_mode_000_recovers_next_cycle(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """権限を戻した次サイクルでは通常どおり critical fallback が届くこと (握り潰していない)."""
        queue = tmp_path / 'queue'
        cfg = Config(session='testsess', default_owner='none', queue_dir=queue, interval=1, notify_queue_enabled=True)
        w = Watcher(cfg=cfg, tmux=FakeTmux('testsess'))
        w.sleep = lambda _s: None
        w.nq.enqueue(project='pj', source='report', priority='critical', message='critical event', dedupe_key='k')

        notifications_dir = queue / 'notifications'
        base = time.time()
        monkeypatch.setattr(time, 'time', lambda: base + w.cfg.critical_fallback_seconds + 1)

        os.chmod(notifications_dir, 0o000)
        try:
            w.cycle()
        finally:
            os.chmod(notifications_dir, 0o755)

        monkeypatch.setattr(time, 'time', lambda: base + w.cfg.critical_fallback_seconds + 1 + 3600)
        w.cycle()

        assert any('[QUEUE]' in m and 'critical' in m for _, m in w.tmux.sent)


def test_posix_cksum_matches_coreutils() -> None:
    """POSIX cksum(1) の既知ベクタ (旧 .discovery_seen の key と一致すること)."""
    assert posix_cksum(b'') == 4294967295
    assert posix_cksum(b'a') == 1220704766
    assert posix_cksum(b'hello world') == 1135714720
    assert posix_cksum(b'/tmp/x.py|# TODO: fix this') == 2509647034


def test_workers_are_addressed_by_window_name(tmp_path: Path) -> None:
    """Worker n は window wn、Dispatcher は window dispatcher を宛先にする (#95)."""
    queue = tmp_path / 'queue'
    queue.mkdir()
    w = Watcher(cfg=Config(session='testsess', queue_dir=queue), tmux=FakeTmux('testsess'))
    assert [w.tmux.target(WORKER_WINDOW[n]) for n in (1, 2, 3, 4)] == [f'testsess:w{n}' for n in (1, 2, 3, 4)]
    assert w.tmux.target('dispatcher') == 'testsess:dispatcher'


def test_legacy_pane_layout_still_works(tmp_path: Path) -> None:
    """Window に分ける前の旧構成 (window 0 に 7 pane) のセッションでも、承認応答と Dispatcher 通知が届く (#95)."""
    queue = tmp_path / 'queue'
    queue.mkdir()
    legacy = {f'testsess:0.{i}' for i in range(7)}
    w = Watcher(cfg=Config(session='testsess', queue_dir=queue), tmux=FakeTmux('testsess', panes=legacy))
    d = make_project(queue, 'pj', session='testsess')
    (d / 'tasks' / 'worker4.yaml').write_text('task_id: T4\n')
    w.refresh_owned_projects()
    w.tmux.captures['testsess:0.6'] = ['Do you want to proceed? (y/n)']
    w.check_workers()
    assert ('testsess:0.6', 'y') in w.tmux.sent
    assert w.notify_dispatcher('hello')
    assert ('testsess:0.0', 'hello') in w.tmux.sent


def test_real_tmux_pane_exists_accepts_window_and_legacy_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tmux.pane_exists は window 名の宛先も旧構成の pane 番号も見つける (#95 の real check で漏れていた)."""
    from watchd import Tmux  # noqa: PLC0415

    out = 's:0.0 s:dispatcher\ns:1.0 s:w1\n'
    monkeypatch.setattr(subprocess, 'run', lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, out, ''))
    t = Tmux('s')
    assert t.pane_exists('s:w1')
    assert t.pane_exists('s:dispatcher')
    assert t.pane_exists('s:0.0')
    assert not t.pane_exists('s:w4')


def test_real_tmux_target_resolves_both_layouts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tmux.target は list-windows の結果で新旧の構成を見分ける."""
    from watchd import Tmux  # noqa: PLC0415

    for names, want in (('dispatcher\nw1\nw2\n', 's:w1'), ('claude\n', 's:0.1')):
        monkeypatch.setattr(
            subprocess, 'run', lambda cmd, names=names, **_kw: subprocess.CompletedProcess(cmd, 0, names, '')
        )
        assert Tmux('s').target('w1') == want


class TestBudget:
    """#54: task の max_wall_clock_min 超過を 1 回だけ通知する (worker は止めない)."""

    @staticmethod
    def _task(d: Path, minutes_ago: int, budget: int | None = 30) -> None:
        created = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(time.time() - minutes_ago * 60))
        lines = ['task_id: T1', f'created_at: "{created}"']
        if budget is not None:
            lines.append(f'max_wall_clock_min: {budget}')
        (d / 'tasks' / 'worker1.yaml').write_text('\n'.join(lines) + '\n')

    @staticmethod
    def _budget_events(w: Watcher) -> list[dict]:
        return [e for e in w.nq.unacked() if '[BUDGET' in e['message']]

    def test_over_budget_notifies_once(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        self._task(d, minutes_ago=45)
        w.refresh_owned_projects()
        w.tmux.captures[f'{w.cfg.session}:w1'] = ['working...']
        w.check_workers()
        w.check_workers()
        events = self._budget_events(w)
        assert len(events) == 1
        assert '30 分' in events[0]['message']
        assert events[0]['priority'] == 'normal'

    def test_budget_with_inline_comment_is_enforced(self, watcher: tuple[Watcher, Path]) -> None:
        """Codex review: `max_wall_clock_min: 30 # 目安` は YAML として正しいので予算として効かせる."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        created = time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(time.time() - 45 * 60))
        (d / 'tasks' / 'worker1.yaml').write_text(
            f'task_id: T1\ncreated_at: "{created}"\nmax_wall_clock_min: 30 # normal budget\n'
        )
        w.refresh_owned_projects()
        w.check_workers()
        assert len(self._budget_events(w)) == 1

    def test_not_notified_again_after_restart_and_ack(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        self._task(d, minutes_ago=45)
        w.refresh_owned_projects()
        w.check_workers()
        for e in self._budget_events(w):
            w.nq.ack(e['event_id'])
        w2 = Watcher(cfg=w.cfg, tmux=w.tmux)  # watcher 再起動相当 (メモリ状態は空)
        w2.sleep = lambda _s: None
        w2.refresh_owned_projects()
        w2.check_workers()
        assert self._budget_events(w2) == []

    def test_within_budget_or_no_budget_is_silent(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        w.refresh_owned_projects()
        self._task(d, minutes_ago=10)
        w.check_workers()
        self._task(d, minutes_ago=600, budget=None)
        w.check_workers()
        assert self._budget_events(w) == []

    def test_reported_task_is_not_checked(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        self._task(d, minutes_ago=45)
        write_report(d)  # task より新しい report = pending ではない
        w.refresh_owned_projects()
        w.check_workers()
        assert self._budget_events(w) == []


class TestGraphSync:
    """#55: report を配達したサイクルで探索グラフを作り直す。失敗しても配達は止めない."""

    def test_delivery_rebuilds_graph(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T1\n')
        write_report(d, task_id='T1')
        w.cycle()
        db = queue / '.graph.db'
        assert db.exists()
        conn = sqlite3.connect(db)
        try:
            assert conn.execute("SELECT state FROM nodes WHERE node_id = 'intent:pj/T1'").fetchone() == ('done',)
        finally:
            conn.close()

    def test_delivery_appends_review_category_candidate(self, watcher: tuple[Watcher, Path]) -> None:
        """#136: 同じ category の指摘が 2 件になったら、sync したサイクルで queue/_inbox.md に候補が 1 行入る."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'reports' / 'archive').mkdir()
        (d / 'reports' / 'archive' / 'T0__review-1.yaml').write_text(
            'task_id: T0\nverdict: approve\nfindings:\n  - category: stale-state\n    description: x\n'
        )
        write_report(d, task_id='T1', issues='[{category: stale-state, issue: y}]')
        w.cycle()
        inbox = queue / '_inbox.md'
        assert inbox.read_text().count('`category:stale-state`') == 1

    def test_graph_failure_does_not_block_delivery(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import graph  # noqa: PLC0415

        def boom(*_a: object, **_k: object) -> None:
            raise RuntimeError('disk on fire')

        monkeypatch.setattr(graph, 'sync', boom)
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, task_id='T1')
        w.cycle()
        assert queued(w)  # report 通知は届いている
        assert w.ledger.is_delivered('pj', ID1)


class TestNextTransition:
    """#34: report の後に task YAML の next_on_pass / next_on_fail から [NEXT] を付ける."""

    RULES = (
        'next_on_pass:\n'
        '  step: cross-review\n'
        '  assign: worker4  # 行末コメントは落とす\n'
        '  template: queue/templates/review.yaml\n'
        '  note: "author が claude なので codex"\n'
        'next_on_fail:\n'
        '  step: human-inbox\n'
        '  assign: dispatcher\n'
    )

    def _deliver(self, w: Watcher, d: Path, task: str | None, **report: str) -> str:
        if task is not None:
            (d / 'tasks' / 'worker1.yaml').write_text(task)
        write_report(d, **{'task_id': 'T1', **report})
        w.refresh_owned_projects()
        w.report_bridge()
        [msg] = queued(w)
        return msg

    def test_pass_and_skipped_pick_on_pass(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        msg = self._deliver(w, d, 'task_id: T1\n' + self.RULES, verify_status='pass')
        assert msg.endswith(
            'attempt=1] [NEXT rule=on_pass step=cross-review assign=worker4 '
            'template=queue/templates/review.yaml note="author が claude なので codex"]'
        )
        task = d / 'tasks' / 'worker1.yaml'
        assert resolve_next(task, {'task_id': 'T1', 'verify_status': 'skipped'}).startswith('[NEXT rule=on_pass ')

    def test_fail_picks_on_fail_even_when_blocked(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        msg = self._deliver(w, d, 'task_id: T1\n' + self.RULES, status='blocked', verify_status='fail')
        assert '[INBOX]' in msg
        assert msg.endswith('[NEXT rule=on_fail step=human-inbox assign=dispatcher]')

    def test_task_without_rules_keeps_body_unchanged(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        msg = self._deliver(w, d, 'task_id: T1\ntitle: x\n', verify_status='pass')
        assert '[NEXT' not in msg
        assert msg.endswith('attempt=1]')

    def test_missing_side_is_none(self, tmp_path: Path) -> None:
        task = tmp_path / 'worker1.yaml'
        task.write_text('task_id: T1\nnext_on_pass:\n  step: review\n  assign: worker4\n')
        assert resolve_next(task, {'task_id': 'T1', 'verify_status': 'fail'}) == '[NEXT none]'
        assert resolve_next(task, {'task_id': 'T1'}) == '[NEXT unresolved reason=verify_status:missing]'
        odd = {'task_id': 'T1', 'verify_status': 'pass] [NEXT x'}
        assert resolve_next(task, odd) == '[NEXT unresolved reason=verify_status:other]'

    @pytest.mark.parametrize(
        'block',
        [
            '  step: review\n',  # assign が無い
            '  note: x\n',
            '  step: review assign=dispatcher\n  assign: worker4\n',  # 区切りを壊す値
            '  step: review\n  assign: worker4\n  note: "ok] [NEXT rule=on_pass step=merge"\n',
            "  step: review\n  assign: worker4\n  note: 'ok\" assign=dispatcher'\n",  # 引用符を閉じる
            '  step: review\n  assign: worker9\n',
        ],
    )
    def test_invalid_rule_is_unresolved_not_a_directive(self, tmp_path: Path, block: str) -> None:
        task = tmp_path / 'worker1.yaml'
        task.write_text('task_id: T1\nnext_on_pass:\n' + block)
        assert (
            resolve_next(task, {'task_id': 'T1', 'verify_status': 'pass'}) == '[NEXT unresolved reason=invalid_rule]'
        )

    @pytest.mark.parametrize(
        ('task', 'reason'),
        [
            ('task_id: T2\n' + RULES, 'task_id_mismatch'),
            (None, 'task_yaml_missing'),
            ('- [broken yaml\n  : :\n', 'task_yaml_unreadable'),
        ],
    )
    def test_unresolved_never_invents_next_and_still_notifies(
        self, watcher: tuple[Watcher, Path], task: str | None, reason: str
    ) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        msg = self._deliver(w, d, task, verify_status='pass')
        assert msg.endswith(f'[NEXT unresolved reason={reason}]')
        assert w.ledger.is_delivered('pj', ID1)


class TestReportArchiveCopy:
    """配達した report の写しを reports/archive/<task_id>__<report_id>.yaml に残す (#78)."""

    @staticmethod
    def _archive(d: Path) -> list[Path]:
        return sorted((d / 'reports' / 'archive').glob('*.yaml'))

    def test_delivered_report_is_copied_verbatim(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        src = write_report(d, task_id='SQUAD-1', summary='"結果"')
        w.refresh_owned_projects()
        w.report_bridge()
        assert len(queued(w)) == 1
        [copy] = self._archive(d)
        assert copy.name == f'SQUAD-1__{ID1}.yaml'
        assert copy.read_bytes() == src.read_bytes()

    def test_redelivery_does_not_add_copies(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, task_id='SQUAD-1')
        w.refresh_owned_projects()
        w.report_bridge()
        w.ledger.path.unlink()  # ledger を失うと同じ report が再配達される
        w.report_bridge()
        assert w.nq.unacked()[0]['attempts'] == 2  # 再配達は起きている
        assert [p.name for p in self._archive(d)] == [f'SQUAD-1__{ID1}.yaml']
        assert not [p for p in (d / 'reports' / 'archive').iterdir() if p.name.startswith('.tmp-')]

    def test_review_without_report_id_is_copied(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        src = write_report(d, name='worker4_review.yaml', report_id=None, status='', task_id='SQUAD-1-review')
        src.write_text('task_id: SQUAD-1-review\nverdict: approve\n')
        w.refresh_owned_projects()
        w.report_bridge()
        [copy] = self._archive(d)
        sha = report_identity(src.read_bytes())[0]
        assert copy.name == f'SQUAD-1-review__review-{sha[:16]}.yaml'
        assert copy.read_bytes() == src.read_bytes()

    def test_invalid_report_and_verdict_are_not_copied(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, report_id=None, task_id='SQUAD-1')  # report_id 欠落 = [REPORT-INVALID]
        (d / 'reports' / 'worker1_verdict.yaml').write_text('task_id: SQUAD-1\nresult: pass\n')  # 配達対象外
        w.refresh_owned_projects()
        w.report_bridge()
        assert len(queued(w, '[REPORT-INVALID')) == 1
        assert self._archive(d) == []

    def test_task_id_cannot_escape_archive_dir(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, task_id='../../x')
        w.refresh_owned_projects()
        w.report_bridge()
        assert [p.name for p in self._archive(d)] == [f'.._.._x__{ID1}.yaml']

    @pytest.mark.skipif(os.geteuid() == 0, reason='root は権限を無視して書ける')
    def test_copy_failure_does_not_stop_delivery(
        self, watcher: tuple[Watcher, Path], capsys: pytest.CaptureFixture
    ) -> None:
        """実ファイルシステムで reports/ を書込み不可にして、写しだけが失敗することを確かめる."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, task_id='SQUAD-1')
        reports = d / 'reports'
        os.chmod(reports, 0o500)  # 読めるが archive/ を作れない
        try:
            w.refresh_owned_projects()
            w.report_bridge()
        finally:
            os.chmod(reports, 0o755)
        assert len(queued(w)) == 1  # 配達は止まらない
        assert w.ledger.is_delivered('pj', ID1)
        assert 'report の写しを archive に残せません' in capsys.readouterr().out
        assert not (reports / 'archive').exists()
        w.report_bridge()  # 配達済みなので次のサイクルで再送も写し直しもしない
        assert len(queued(w)) == 1

    def test_two_tasks_on_same_worker_keep_both_results(self, watcher: tuple[Watcher, Path]) -> None:
        """Issue #78 受け入れ条件: report を上書きしても graph sync 後に両方の result が残る."""
        pytest.importorskip('yaml')
        import graph  # noqa: PLC0415

        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        w.refresh_owned_projects()
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T1\n')
        write_report(d, task_id='T1')
        w.report_bridge()
        # watchd が T1 を退避し (SQUAD-355)、Dispatcher が T2 を発注し、worker が同じ report ファイルを上書きする
        assert (d / 'tasks' / 'archive' / 'worker1_T1.yaml').is_file()
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T2\n')
        write_report(d, report_id=ID2, task_id='T2')
        w.report_bridge()
        assert len(queued(w)) == 2
        graph.sync(queue)
        conn = sqlite3.connect(graph.default_db_path(queue))
        try:
            nodes = dict(conn.execute('SELECT node_id, state FROM nodes'))
            edges = set(conn.execute("SELECT src_id, dst_id FROM edges WHERE rel = 'yields'"))
        finally:
            conn.close()
        assert nodes[f'result:{ID1}'] == 'completed'
        assert nodes[f'result:{ID2}'] == 'completed'
        assert {('intent:pj/T1', f'result:{ID1}'), ('intent:pj/T2', f'result:{ID2}')} <= edges
        assert nodes['intent:pj/T1'] == 'done'  # 上書き前は unreported (#78 の症状) だった

    def test_copy_keeps_source_mtime_so_late_delivery_is_not_fresh(self, watcher: tuple[Watcher, Path]) -> None:
        """Codex review: 写しの mtime がコピー時刻だと、completed_at の無い古い report が再発注後の結果に見える."""
        pytest.importorskip('yaml')
        import graph  # noqa: PLC0415

        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        src = write_report(d, task_id='T1')  # completed_at なし
        os.utime(src, (1000, 1000))
        task = d / 'tasks' / 'worker1.yaml'
        task.write_text('task_id: T1\n')  # 差し戻しで同じ task が再発注された (report より新しい)
        os.utime(task, (2000, 2000))
        w.refresh_owned_projects()
        w.report_bridge()  # watchd が遅れて、再発注の後に配達・写しをする
        [copy] = self._archive(d)
        assert copy.stat().st_mtime == 1000
        graph.sync(queue)
        conn = sqlite3.connect(graph.default_db_path(queue))
        try:
            [(state,)] = conn.execute("SELECT state FROM nodes WHERE node_id = 'intent:pj/T1'").fetchall()
        finally:
            conn.close()
        assert state == 'running'

    def test_report_id_cannot_escape_archive_dir(self, watcher: tuple[Watcher, Path]) -> None:
        """report_id は delivery_key が UUID に正規化するが、写しの名前でも念のため / を使わせない."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        w._archive_copy(str(d / 'reports' / 'worker1_report.yaml'), '../../x', 'f' * 64, {'task_id': 'T'}, b'a', 0)  # noqa: SLF001
        assert [p.name for p in self._archive(d)] == ['T__.._.._x.yaml']


class TestVerdictHistory:
    """verifier の verdict を attempt ごとに verdicts/ へ写す (SQUAD-397)."""

    @staticmethod
    def _hist(d: Path) -> list[Path]:
        return sorted((d / 'verdicts').glob('*.yaml')) if (d / 'verdicts').is_dir() else []

    @staticmethod
    def _verdict(d: Path, body: str, mtime: int) -> Path:
        p = d / 'reports' / 'worker1_verdict.yaml'
        p.write_text(body)
        os.utime(p, (mtime, mtime))
        return p

    def test_each_attempt_is_kept_after_overwrite(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        w.refresh_owned_projects()
        v1 = 'task_id: SQUAD-1\nattempt: 1\nresult: fail\n'
        self._verdict(d, v1, 1000)
        w.archive_verdicts()
        v2 = 'task_id: SQUAD-1\nattempt: "2"\nresult: pass\n'
        self._verdict(d, v2, 2000)
        w.archive_verdicts()
        w.archive_verdicts()  # 同じ内容は増やさない
        hist = self._hist(d)
        assert [p.read_text() for p in hist] == [v1, v2]
        assert [p.name.split('__')[:2] for p in hist] == [['SQUAD-1', 'attempt1'], ['SQUAD-1', 'attempt2']]
        assert [p.stat().st_mtime for p in hist] == [1000, 2000]  # 元の verdict の mtime を残す
        assert not [p for p in (d / 'verdicts').iterdir() if p.name.startswith('.tmp-')]

    def test_incomplete_verdict_is_not_copied(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        w.refresh_owned_projects()
        for body in (
            'task_id: SQUAD-1\nresult: pass\n',
            'attempt: 1\nresult: pass\n',
            'task_id: SQUAD-1\nattempt: x\nresult: pass\n',
        ):
            self._verdict(d, body, 1000)
            w.archive_verdicts()
        assert self._hist(d) == []

    def test_verdict_without_valid_result_is_not_copied(self, watcher: tuple[Watcher, Path]) -> None:
        """途中書き込みで result がまだ無い verdict や、schema に無い result は写さない (SQUAD-400 B1)."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        w.refresh_owned_projects()
        for body in (
            'task_id: SQUAD-1\nattempt: 1\n',
            'task_id: SQUAD-1\nattempt: 1\nresult:\n',
            'task_id: SQUAD-1\nattempt: 1\nresult: ok\n',
        ):
            self._verdict(d, body, 1000)
            w.archive_verdicts()
        assert self._hist(d) == []
        # result まで書き終われば写す
        for result in ('pass', 'fail', 'inconclusive'):
            self._verdict(d, f'task_id: SQUAD-1\nattempt: 1\nresult: "{result}"\n', 1000)
            w.archive_verdicts()
        assert len(self._hist(d)) == 3

    def test_unsafe_task_id_stays_in_history_dir(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        w.refresh_owned_projects()
        self._verdict(d, 'task_id: ../../x\nattempt: 1\nresult: pass\n', 1000)
        w.archive_verdicts()
        [p] = self._hist(d)
        assert p.name.startswith('.._.._x__attempt1__')

    def test_cycle_archives_verdicts(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        self._verdict(d, 'task_id: SQUAD-1\nattempt: 1\nresult: pass\n', 1000)
        w.cycle()
        assert len(self._hist(d)) == 1

    @pytest.mark.skipif(os.geteuid() == 0, reason='root は権限を無視して書ける')
    def test_copy_failure_does_not_stop_delivery(
        self, watcher: tuple[Watcher, Path], capsys: pytest.CaptureFixture
    ) -> None:
        """実ファイルシステムで project dir を書込み不可にし、写しだけが失敗して配達は続くことを確かめる."""
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        write_report(d, task_id='SQUAD-1')
        self._verdict(d, 'task_id: SQUAD-1\nattempt: 1\nresult: pass\n', 1000)
        os.chmod(d, 0o500)  # verdicts/ を作れない
        try:
            w.cycle()
            w.cycle()
        finally:
            os.chmod(d, 0o755)
        assert len(queued(w)) == 1
        err = capsys.readouterr()
        logged = err.out + err.err
        assert logged.count('verdict の履歴を残せません') == 1  # 同じ失敗を毎サイクル書かない
        w.cycle()  # 権限が戻れば次のサイクルで写す
        assert len(self._hist(d)) == 1


class TestTaskYamlTriggersGraphSync:
    """task YAML の発注・書換・移動で次サイクルに graph sync が走る (#84)."""

    def _synced(self, w: Watcher, calls: list) -> bool:
        before = len(calls)
        w.refresh_owned_projects()
        w.sync_graph()
        return len(calls) > before

    def test_sync_only_on_task_change(self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch) -> None:
        w, queue = watcher
        import graph  # noqa: PLC0415

        calls: list = []
        monkeypatch.setattr(graph, 'sync', lambda q, **_kw: calls.append(q) or (0, 0))
        d = make_project(queue, 'pj', session='testsess')
        assert self._synced(w, calls)  # 起動直後の 1 回
        assert not self._synced(w, calls)  # 何も変わらない
        task = d / 'tasks' / 'worker1.yaml'
        task.write_text('task_id: T1\n')
        assert self._synced(w, calls)  # 発注
        assert not self._synced(w, calls)
        os.utime(task, ns=(1, 1))
        assert self._synced(w, calls)  # mtime 変化
        assert not self._synced(w, calls)
        task.write_text('task_id: T2\n')
        os.utime(task, ns=(1, 1))  # 内容だけ変えて mtime を戻しても ctime で拾う
        assert self._synced(w, calls)
        (d / 'tasks' / 'archive').mkdir()
        task.rename(d / 'tasks' / 'archive' / 'T1.yaml')
        assert self._synced(w, calls)  # archive へ移動
        assert not self._synced(w, calls)
        (d / 'tasks' / 'archive' / 'T1.yaml').unlink()
        assert self._synced(w, calls)  # 削除


class TestGraphSyncRetry:
    """sync 失敗は dirty を残して backoff 再試行し、成功で回復する (#84 Codex 再レビュー)."""

    def test_failure_retries_with_backoff_and_recovers(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        w, queue = watcher
        import graph  # noqa: PLC0415

        make_project(queue, 'pj', session='testsess')
        calls: list = []
        logs: list[str] = []
        w.log = logs.append
        fail = [True]

        def fake_sync(q: Path, **_kw: object) -> tuple[int, int]:
            calls.append(q)
            if fail[0]:
                raise RuntimeError('boom')
            return (1, 2)

        monkeypatch.setattr(graph, 'sync', fake_sync)
        w.refresh_owned_projects()
        w.sync_graph()
        assert len(calls) == 1
        w.sync_graph()  # backoff 中は呼ばない (署名も変わっていない)
        assert len(calls) == 1
        w._graph_retry_at = 0.0  # noqa: SLF001
        w.sync_graph()
        assert len(calls) == 2
        assert sum('更新に失敗' in m for m in logs) == 1  # ログは初回だけ
        fail[0] = False
        w._graph_retry_at = 0.0  # noqa: SLF001
        w.sync_graph()
        assert len(calls) == 3
        assert any('回復' in m for m in logs)
        w.sync_graph()  # 成功後は dirty が落ちる
        assert len(calls) == 3


# ---------- web からの指示 (#85) ----------

IDLE = '╭───╮\n│ > │\n╰───╯\n  ⏵⏵ auto mode on\n'
BUSY = '✶ Thinking… (12s · esc to interrupt)\n'


def write_instruction(
    queue: Path, name: str, body: str = '見て', project: str = 'pj', session: str = 'testsess'
) -> Path:
    p = queue / 'instructions' / session / f'{name}.json'
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({'id': name, 'session': session, 'project': project, 'body': body, 'delivered_at': ''}))
    return p


def _instr(p: Path) -> dict:
    return json.loads(p.read_text())


class TestInstructions:
    """squad web が queue/instructions/<session>/ に書いた指示を、Dispatcher が待機中のときだけ 1 回渡す."""

    def test_idle_dispatcher_gets_oldest_once_with_delivered_at(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        w.tmux.captures['testsess:dispatcher'] = [IDLE]
        b = write_instruction(queue, '20261106T000002000000Z-bbbb', body='2 件目')
        a = write_instruction(queue, '20261106T000001000000Z-aaaa', body='PR #9 を\n見て\x1b[2J;', project='p\nj')
        w.deliver_instructions()
        assert w.tmux.sent == [
            (
                'testsess:dispatcher',
                '[squad-web 指示] [project: p j] PR #9 を 見て [2J; [id=20261106T000001000000Z-aaaa]',
            ),
            ('testsess:dispatcher', 'Enter'),
        ]
        assert _instr(a)['delivered_at'] and not _instr(b)['delivered_at']  # 1 サイクル 1 件
        w._sent_to_dispatcher = False  # noqa: SLF001 (次のサイクル)
        w.deliver_instructions()
        assert [m for _, m in w.tmux.sent if m != 'Enter'][1].startswith('[squad-web 指示] [project: pj] 2 件目')
        w._sent_to_dispatcher = False  # noqa: SLF001 (次のサイクル)
        w.deliver_instructions()
        assert len(w.tmux.sent) == 4  # 渡し終えたら何も送らない
        assert sorted(p.name for p in (queue / 'instructions' / 'testsess').glob('*.json')) == sorted([a.name, b.name])

    def test_busy_dispatcher_waits_then_gets_it_once(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        p = write_instruction(queue, 'x')
        for screen in (BUSY, 'Do you want to proceed?\n 1. Yes\n'):  # 作業中 / 許可待ち
            w.tmux.captures['testsess:dispatcher'] = [screen]
            w.deliver_instructions()
            assert w.tmux.sent == [] and not _instr(p)['delivered_at']
        w.tmux.captures['testsess:dispatcher'] = [IDLE]
        w.deliver_instructions()
        assert len(w.tmux.sent) == 2 and _instr(p)['delivered_at']

    def test_restart_does_not_send_again(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        w.tmux.captures['testsess:dispatcher'] = [IDLE]
        write_instruction(queue, 'x')
        w.deliver_instructions()
        again = Watcher(cfg=w.cfg, tmux=w.tmux)  # watchd の再起動
        again.sleep = lambda _s: None
        again.deliver_instructions()
        assert len(w.tmux.sent) == 2

    def test_not_stacked_on_a_report_sent_in_the_same_cycle(self, watcher: tuple[Watcher, Path]) -> None:
        """同じサイクルで pane 0 に送った直後は、作業中の表示が出る前でも重ねて打ち込まない."""
        w, queue = watcher
        w.cfg.notify_queue_enabled = False  # report は pane 0 へ直送
        d = make_project(queue, 'pj', session='testsess')
        write_report(d)
        p = write_instruction(queue, 'x')
        w.tmux.captures['testsess:dispatcher'] = [IDLE]
        w.cycle()
        assert not _instr(p)['delivered_at'] and all('squad-web' not in m for _, m in w.tmux.sent)
        n = len(w.tmux.sent)
        w.cycle()  # 次のサイクル (report は配達済み) で渡す
        assert _instr(p)['delivered_at'] and w.tmux.sent[n][1].startswith('[squad-web 指示]')

    def test_send_failure_marks_failed_and_is_not_retried(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        w.tmux.captures['testsess:dispatcher'] = [IDLE]
        w.tmux.fail_send = True
        p = write_instruction(queue, 'x')
        w.deliver_instructions()
        assert _instr(p)['failed_at'] and not _instr(p)['delivered_at']
        w.tmux.fail_send = False
        w._sent_to_dispatcher = False  # noqa: SLF001 (次のサイクル)
        w.deliver_instructions()
        assert w.tmux.sent == []

    def test_other_sessions_and_broken_files_are_left_alone(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        w.tmux.captures['testsess:dispatcher'] = [IDLE]
        other = write_instruction(queue, 'x', session='other')
        broken = queue / 'instructions' / 'testsess' / 'a.json'
        broken.parent.mkdir(parents=True)
        broken.write_text('{not json')
        (queue / 'instructions' / 'testsess' / 'b.json').write_text('{"body": "  "}')
        w.deliver_instructions()
        assert w.tmux.sent == [] and not _instr(other)['delivered_at'] and broken.read_text() == '{not json'

    def test_new_instruction_marks_graph_dirty_and_log_has_no_body(
        self, watcher: tuple[Watcher, Path], capsys: pytest.CaptureFixture[str]
    ) -> None:
        w, queue = watcher
        w.deliver_instructions()
        w._graph_dirty = False  # noqa: SLF001
        w.tmux.captures['testsess:dispatcher'] = [BUSY]
        write_instruction(queue, 'x', body='ひみつの本文')
        w.deliver_instructions()  # 渡す前でも活動タブに出すため sync し直す
        assert w._graph_dirty  # noqa: SLF001
        w.tmux.captures['testsess:dispatcher'] = [IDLE]
        w.deliver_instructions()
        assert 'ひみつの本文' not in capsys.readouterr().out

    def test_unwritable_dir_skips_without_sending(self, watcher: tuple[Watcher, Path]) -> None:
        """delivered_at を書けないなら送らない (書けないまま送ると再起動で二重に送る). 実ファイルシステムで再現."""
        if os.geteuid() == 0:
            pytest.skip('root では権限で書き込みを止められない')
        w, queue = watcher
        w.tmux.captures['testsess:dispatcher'] = [IDLE]
        p = write_instruction(queue, 'x')
        os.chmod(p.parent, 0o500)
        try:
            w.deliver_instructions()
        finally:
            os.chmod(p.parent, 0o700)
        assert w.tmux.sent == [] and not _instr(p)['delivered_at']


def test_capture_drops_blank_lines_below_the_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """出力が背の高い pane の上の方にあっても、末尾の空行でスピナー行を切り落とさない (待機中と誤読しない)."""
    from squad import detect_status  # noqa: PLC0415
    from watchd import Tmux  # noqa: PLC0415

    screen = BUSY + '\n' * 60
    monkeypatch.setattr(subprocess, 'run', lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, screen, ''))
    assert detect_status(Tmux('s').capture('s:dispatcher'))['status'] == 'busy'


def test_two_watchers_on_one_session_send_once(watcher: tuple[Watcher, Path]) -> None:
    """同じ session の watchd が 2 つ動いていても (旧プロセスが残った再起動等)、指示は 1 回だけ打ち込む."""
    import fcntl  # noqa: PLC0415

    w, queue = watcher
    w.tmux.captures['testsess:dispatcher'] = [IDLE]
    p = write_instruction(queue, 'x')
    other = os.open(p.parent / '.lock', os.O_RDWR | os.O_CREAT)
    fcntl.flock(other, fcntl.LOCK_EX)  # もう 1 つの watchd が印付け〜送信の最中
    try:
        w.deliver_instructions()
        assert w.tmux.sent == [] and not _instr(p)['delivered_at']
    finally:
        os.close(other)
    data = _instr(p)
    p.write_text(json.dumps({**data, 'delivered_at': '2026-11-06T00:00:00+00:00'}))  # 相手が渡し終えた
    w.deliver_instructions()
    assert w.tmux.sent == []


class TestArchiveTaskOnDeliver:
    """SQUAD-355: report を配達したら同じ task_id の tasks/worker{N}.yaml を tasks/archive/ へ退避する.

    再起動した worker (とくに W4) が残った task YAML を読んで完了済みの task を再実行し、
    report / review を上書きする事故を防ぐ。退避した後も次手 [NEXT] / measure_task_cost /
    check_report_yaml / keep_context の差し戻しが task YAML を引けることも確かめる。
    """

    TASK = 'task_id: T1\ntitle: x\n' + TestNextTransition.RULES

    @staticmethod
    def _setup(w: Watcher, queue: Path, n: int = 1, task: str = TASK) -> Path:
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / f'worker{n}.yaml').write_text(task)
        w.refresh_owned_projects()
        return d

    @staticmethod
    def _archived(d: Path) -> list[str]:
        archive = d / 'tasks' / 'archive'
        return sorted(p.name for p in archive.iterdir()) if archive.is_dir() else []

    def test_completed_report_moves_task_yaml_to_archive(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = self._setup(w, queue)
        src = d / 'tasks' / 'worker1.yaml'
        os.utime(src, (1_700_000_000, 1_700_000_000))
        write_report(d, task_id='T1', verify_status='pass')
        w.report_bridge()
        assert not src.exists()
        moved = d / 'tasks' / 'archive' / 'worker1_T1.yaml'
        assert moved.read_text() == self.TASK
        assert moved.stat().st_mtime == 1_700_000_000  # graph sync / trace が発注時刻に使うので保つ
        assert self._archived(d) == ['worker1_T1.yaml']  # 一時ファイルを残さない
        [msg] = queued(w)
        assert '[NEXT rule=on_pass step=cross-review' in msg  # 退避は次手を決めた後
        assert w.ledger.is_delivered('pj', ID1)

    def test_failed_report_and_review_also_archive(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = self._setup(w, queue)
        (d / 'tasks' / 'worker4.yaml').write_text('task_id: T1-review\n')
        write_report(d, task_id='T1', status='failed', verify_status='fail')
        (d / 'reports' / 'worker4_review.yaml').write_text('task_id: T1-review\nverdict: approve\n')
        w.report_bridge()
        assert self._archived(d) == ['worker1_T1.yaml', 'worker4_T1-review.yaml']
        assert not (d / 'tasks' / 'worker4.yaml').exists()

    @pytest.mark.parametrize('status', ['blocked', 'in_progress', 'progress', 'completed_pending_user_approval'])
    def test_non_terminal_report_keeps_task_yaml(self, watcher: tuple[Watcher, Path], status: str) -> None:
        """Progress や blocked では退避しない。後で completed が来たときに退避する."""
        w, queue = watcher
        d = self._setup(w, queue)
        write_report(d, task_id='T1', status=status, verify_status='fail')
        w.report_bridge()
        assert len(queued(w)) == 1
        assert (d / 'tasks' / 'worker1.yaml').read_text() == self.TASK
        assert self._archived(d) == []
        write_report(d, report_id=ID2, task_id='T1', status='completed', verify_status='pass')
        w.report_bridge()
        assert self._archived(d) == ['worker1_T1.yaml']

    def test_blocked_review_keeps_task_yaml(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = self._setup(w, queue, n=4, task='task_id: R1\n')
        (d / 'reports' / 'worker4_review.yaml').write_text('task_id: R1\nstatus: blocked\n')
        w.report_bridge()
        assert (d / 'tasks' / 'worker4.yaml').exists()

    def test_next_task_already_written_is_not_moved(self, watcher: tuple[Watcher, Path]) -> None:
        """Dispatcher が次の task を書いた後に前の report が配達されても、次の task は動かさない."""
        w, queue = watcher
        d = self._setup(w, queue, task='task_id: T2\n')
        write_report(d, task_id='T1', verify_status='pass')
        w.report_bridge()
        assert (d / 'tasks' / 'worker1.yaml').read_text() == 'task_id: T2\n'
        assert self._archived(d) == []

    def test_invalid_report_does_not_archive(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = self._setup(w, queue)
        write_report(d, report_id=None, task_id='T1')
        w.report_bridge()
        assert len(queued(w, '[REPORT-INVALID')) == 1
        assert (d / 'tasks' / 'worker1.yaml').exists()

    @pytest.mark.skipif(os.geteuid() == 0, reason='root では権限チェックが効かないため skip')
    def test_queue_write_failure_does_not_archive(self, watcher: tuple[Watcher, Path]) -> None:
        """配達 (queue への書込み) に失敗したら退避しない。実 filesystem の権限で queue を壊す."""
        w, queue = watcher
        d = self._setup(w, queue)
        write_report(d, task_id='T1', verify_status='pass')
        notifications = w.nq.dir
        notifications.mkdir(parents=True)
        os.chmod(notifications, 0o500)
        try:
            w.report_bridge()
            assert not w.ledger.is_delivered('pj', ID1)
            assert (d / 'tasks' / 'worker1.yaml').exists()
            assert self._archived(d) == []
        finally:
            os.chmod(notifications, 0o755)

    def test_ledger_commit_failure_does_not_archive(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        w, queue = watcher
        d = self._setup(w, queue)
        write_report(d, task_id='T1', verify_status='pass')
        monkeypatch.setattr(w.ledger, 'commit', lambda *_a: False)
        w.report_bridge()
        assert len(queued(w)) == 1  # queue には積めた
        assert (d / 'tasks' / 'worker1.yaml').exists()
        assert self._archived(d) == []

    @pytest.mark.skipif(os.geteuid() == 0, reason='root では権限チェックが効かないため skip')
    def test_unwritable_tasks_dir_keeps_delivery(self, watcher: tuple[Watcher, Path]) -> None:
        """退避に失敗しても配達は確定し、watcher は止まらない (task YAML は残る)."""
        w, queue = watcher
        d = self._setup(w, queue)
        write_report(d, task_id='T1', verify_status='pass')
        tasks = d / 'tasks'
        os.chmod(tasks, 0o500)
        try:
            w.report_bridge()
        finally:
            os.chmod(tasks, 0o755)
        assert w.ledger.is_delivered('pj', ID1)
        assert (tasks / 'worker1.yaml').read_text() == self.TASK

    # ---- SQUAD-361 B1: 退避の失敗を配達と別に再試行する ----

    @pytest.mark.skipif(os.geteuid() == 0, reason='root では権限チェックが効かないため skip')
    def test_archive_retried_after_permission_restored(self, watcher: tuple[Watcher, Path]) -> None:
        """tasks/ に書けず退避に失敗しても、権限が戻った次のサイクルで一度だけ退避し、通知は増やさない."""
        w, queue = watcher
        d = self._setup(w, queue)
        write_report(d, task_id='T1', verify_status='pass')
        tasks = d / 'tasks'
        os.chmod(tasks, 0o500)
        try:
            w.report_bridge()
            w.report_bridge()  # 権限が戻るまでは何度回しても残す
        finally:
            os.chmod(tasks, 0o755)
        assert w.ledger.is_delivered('pj', ID1)
        assert (tasks / 'worker1.yaml').exists()
        w.report_bridge()
        assert not (tasks / 'worker1.yaml').exists()
        assert self._archived(d) == ['worker1_T1.yaml']
        w.report_bridge()
        assert self._archived(d) == ['worker1_T1.yaml']
        assert len(queued(w)) == 1

    @pytest.mark.skipif(os.geteuid() == 0, reason='root では権限チェックが効かないため skip')
    def test_archive_retried_after_restart(self, watcher: tuple[Watcher, Path]) -> None:
        """退避に失敗したまま watchd が再起動しても、新しい watchd が一度だけ退避する."""
        w, queue = watcher
        d = self._setup(w, queue)
        write_report(d, task_id='T1', verify_status='pass')
        tasks = d / 'tasks'
        os.chmod(tasks, 0o500)
        try:
            w.report_bridge()
        finally:
            os.chmod(tasks, 0o755)
        w2 = Watcher(cfg=w.cfg, tmux=FakeTmux('testsess'))
        w2.sleep = lambda _s: None
        w2.refresh_owned_projects()
        w2.report_bridge()
        w2.report_bridge()
        assert not (tasks / 'worker1.yaml').exists()
        assert self._archived(d) == ['worker1_T1.yaml']
        assert len(queued(w2)) == 1  # 最初の配達分だけ

    @pytest.mark.skipif(os.geteuid() == 0, reason='root では権限チェックが効かないため skip')
    def test_archive_retry_leaves_next_task_alone(self, watcher: tuple[Watcher, Path]) -> None:
        """退避に失敗している間に次の task が書かれたら、再試行でそれを動かさず予定を終える."""
        w, queue = watcher
        d = self._setup(w, queue)
        write_report(d, task_id='T1', verify_status='pass')
        tasks = d / 'tasks'
        os.chmod(tasks, 0o500)
        try:
            w.report_bridge()
        finally:
            os.chmod(tasks, 0o755)
        (tasks / 'worker1.yaml').write_text('task_id: T2\n')
        w.report_bridge()
        assert (tasks / 'worker1.yaml').read_text() == 'task_id: T2\n'
        assert self._archived(d) == []
        assert w.ledger.task_archives(['pj']) == []

    # ---- SQUAD-361 B2: 書き手との競合 ----

    def test_late_write_through_fd_opened_before_rename_is_restored(self, watcher: tuple[Watcher, Path]) -> None:
        """退避の前に開かれた fd (追記) へ退避後に書かれても、次のサイクルで tasks/ に戻す."""
        w, queue = watcher
        d = self._setup(w, queue)
        src = d / 'tasks' / 'worker1.yaml'
        os.utime(src, (1_700_000_000, 1_700_000_000))
        write_report(d, task_id='T1', verify_status='pass')
        with src.open('a') as fh:  # 書き手が開いた後に watchd が退避する
            w.report_bridge()
            assert not src.exists()
            fh.write('addendum: x\n')
        w.report_bridge()
        assert src.read_text() == self.TASK + 'addendum: x\n'
        assert self._archived(d) == []
        w.report_bridge()  # 戻したものを再び退避しない
        assert src.exists()
        assert len(queued(w)) == 1

    def test_truncating_writer_opened_before_rename_keeps_task(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """O_TRUNC で開いた fd (`>` や open(.., "w")) は、rename の直前に開かれても中身の照合で戻す."""
        w, queue = watcher
        d = self._setup(w, queue)
        src = d / 'tasks' / 'worker1.yaml'
        os.utime(src, (1_700_000_000, 1_700_000_000))
        write_report(d, task_id='T1', verify_status='pass')
        real_rename = os.rename
        opened = []

        def rename(a: str, b: str) -> None:
            if Path(a) == src and not opened:
                opened.append(src.open('w'))  # 照合の後・rename の前に開かれて切り詰められた
            real_rename(a, b)

        monkeypatch.setattr(os, 'rename', rename)
        w.report_bridge()
        opened[0].write('task_id: T2\n')
        opened[0].close()
        assert src.read_text() == 'task_id: T2\n'
        assert self._archived(d) == []

    def test_replacing_writer_just_before_rename_keeps_task(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Claude Code の Write ツール (temp file + rename, SQUAD-368 で実測) が照合と rename の間に書いても戻す."""
        w, queue = watcher
        d = self._setup(w, queue)
        src = d / 'tasks' / 'worker1.yaml'
        os.utime(src, (1_700_000_000, 1_700_000_000))
        write_report(d, task_id='T1', verify_status='pass')
        real_rename = os.rename
        done = []

        def rename(a: str, b: str) -> None:
            if Path(a) == src and not done:
                tmp = src.with_name('worker1.yaml.tmp.1.abc')
                tmp.write_text('task_id: T2\n')
                real_rename(tmp, src)  # 書き手の置き換えが先に済んだ
                done.append(1)
            real_rename(a, b)

        monkeypatch.setattr(os, 'rename', rename)
        w.report_bridge()
        assert src.read_text() == 'task_id: T2\n'
        assert self._archived(d) == []

    def test_late_write_after_verify_window_is_not_restored(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """見張りの期限を過ぎた書込みは戻さない (残るリスクの境界)."""
        monkeypatch.setattr(watchd, 'TASK_ARCHIVE_VERIFY_SECONDS', 0)
        w, queue = watcher
        d = self._setup(w, queue)
        src = d / 'tasks' / 'worker1.yaml'
        os.utime(src, (1_700_000_000, 1_700_000_000))
        write_report(d, task_id='T1', verify_status='pass')
        with src.open('a') as fh:
            w.report_bridge()
            w.report_bridge()  # 期限切れで見張りを終える
            assert w.ledger.task_archives(['pj']) == []
            fh.write('addendum: x\n')
        w.report_bridge()
        assert not src.exists()
        assert (d / 'tasks' / 'archive' / 'worker1_T1.yaml').read_text() == self.TASK + 'addendum: x\n'

    def test_late_write_restored_when_same_content_was_archived(self, watcher: tuple[Watcher, Path]) -> None:
        """同じ中身が退避済みで重複を作らないときも、書き手の開いている inode を残して遅い書込みを戻す."""
        w, queue = watcher
        d = self._setup(w, queue)
        src = d / 'tasks' / 'worker1.yaml'
        os.utime(src, (1_700_000_000, 1_700_000_000))
        archive = d / 'tasks' / 'archive'
        archive.mkdir()
        (archive / 'worker1_T1.yaml').write_text(self.TASK)  # Dispatcher が手で cp 済み
        write_report(d, task_id='T1', verify_status='pass')
        with src.open('a') as fh:
            w.report_bridge()
            assert self._archived(d) == ['worker1_T1.yaml']
            fh.write('addendum: x\n')
        w.report_bridge()
        assert src.read_text() == self.TASK + 'addendum: x\n'

    @staticmethod
    def _fail_once(monkeypatch: pytest.MonkeyPatch, obj: object, name: str) -> list[int]:
        """obj.name の 1 回目の呼び出しだけ False を返す (ledger の一時的な書込み失敗)."""
        real = getattr(obj, name)
        calls: list[int] = []

        def fake(*a: object, **k: object) -> bool:
            calls.append(1)
            return False if len(calls) == 1 else real(*a, **k)

        monkeypatch.setattr(obj, name, fake)
        return calls

    @pytest.mark.parametrize('restart', [False, True])
    def test_late_write_restored_when_recording_dest_fails(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch, restart: bool
    ) -> None:
        """SQUAD-368 B2-STATE-LOSS: 退避後に退避先を ledger へ書けなくても、見張りを失わず遅い書込みを戻す."""
        w, queue = watcher
        d = self._setup(w, queue)
        src = d / 'tasks' / 'worker1.yaml'
        os.utime(src, (1_700_000_000, 1_700_000_000))
        write_report(d, task_id='T1', verify_status='pass')
        calls = self._fail_once(monkeypatch, w.ledger, 'task_archive_moved')
        with src.open('a') as fh:  # rename の前に開かれた、切り詰めない fd
            w.report_bridge()
            assert calls and not src.exists()
            assert w.ledger.task_archives(['pj']) != []  # 予定を消していない
            w.report_bridge()  # 退避先の記録に失敗した後のサイクル (source は無い)
            assert w.ledger.task_archives(['pj']) != []
            fh.write('addendum: x\n')
        if restart:
            w = Watcher(cfg=w.cfg, tmux=FakeTmux('testsess'))
            w.sleep = lambda _s: None
            w.refresh_owned_projects()
        w.report_bridge()
        assert src.read_text() == self.TASK + 'addendum: x\n'
        assert self._archived(d) == []

    def test_pre_rename_record_failure_keeps_task(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """見張りに要る inode / size / mtime を ledger に残せなければ、rename せずに次のサイクルでやり直す."""
        w, queue = watcher
        d = self._setup(w, queue)
        src = d / 'tasks' / 'worker1.yaml'
        os.utime(src, (1_700_000_000, 1_700_000_000))
        write_report(d, task_id='T1', verify_status='pass')
        self._fail_once(monkeypatch, w.ledger, 'task_archive_moving')
        w.report_bridge()
        assert src.read_text() == self.TASK
        assert self._archived(d) == []
        w.report_bridge()
        assert not src.exists()
        assert self._archived(d) == ['worker1_T1.yaml']
        assert len(queued(w)) == 1

    @pytest.mark.skipif(os.geteuid() == 0, reason='root では権限チェックが効かないため skip')
    def test_rename_failure_left_in_verify_is_retried(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Rename に失敗し pending にも戻せず verify のまま残っても、source の inode を見て退避をやり直す."""
        w, queue = watcher
        d = self._setup(w, queue)
        tasks = d / 'tasks'
        os.utime(tasks / 'worker1.yaml', (1_700_000_000, 1_700_000_000))
        write_report(d, task_id='T1', verify_status='pass')
        self._fail_once(monkeypatch, w.ledger, 'task_archive_retry')
        os.chmod(tasks, 0o500)
        try:
            w.report_bridge()
        finally:
            os.chmod(tasks, 0o755)
        [row] = w.ledger.task_archives(['pj'])
        assert row['state'] == 'verify'
        w.report_bridge()  # verify: source がまだ退避した inode → pending に戻す
        w.report_bridge()
        assert not (tasks / 'worker1.yaml').exists()
        assert self._archived(d) == ['worker1_T1.yaml']

    def test_late_write_does_not_clobber_new_task(self, watcher: tuple[Watcher, Path]) -> None:
        """退避先への遅い書込みを見つけても、tasks/ に新しい task があれば上書きしない."""
        w, queue = watcher
        d = self._setup(w, queue)
        src = d / 'tasks' / 'worker1.yaml'
        os.utime(src, (1_700_000_000, 1_700_000_000))
        write_report(d, task_id='T1', verify_status='pass')
        with src.open('a') as fh:
            w.report_bridge()
            fh.write('addendum: x\n')
        src.write_text('task_id: T2\n')
        w.report_bridge()
        assert src.read_text() == 'task_id: T2\n'
        assert self._archived(d) == ['worker1_T1.yaml']
        assert w.ledger.task_archives(['pj']) == []

    def test_name_collision_follows_archive_convention(self, watcher: tuple[Watcher, Path]) -> None:
        """同じ名前が既にあれば上書きせず worker{N}_<task_id>_<YYYYMMDDHHMMSS>.yaml にする."""
        w, queue = watcher
        d = self._setup(w, queue)
        archive = d / 'tasks' / 'archive'
        archive.mkdir()
        (archive / 'worker1_T1.yaml').write_text('task_id: T1\ntitle: old\n')
        write_report(d, task_id='T1', verify_status='pass')
        w.report_bridge()
        names = self._archived(d)
        assert names[0] == 'worker1_T1.yaml'
        assert (archive / 'worker1_T1.yaml').read_text() == 'task_id: T1\ntitle: old\n'
        assert len(names) == 2 and re.fullmatch(r'worker1_T1_\d{14}\.yaml', names[1])
        assert (archive / names[1]).read_text() == self.TASK

    def test_same_content_already_archived_is_not_duplicated(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = self._setup(w, queue)
        archive = d / 'tasks' / 'archive'
        archive.mkdir()
        (archive / 'worker1_T1.yaml').write_text(self.TASK)  # Dispatcher が手で cp 済み
        write_report(d, task_id='T1', verify_status='pass')
        w.report_bridge()
        assert self._archived(d) == ['worker1_T1.yaml']
        assert not (d / 'tasks' / 'worker1.yaml').exists()

    def test_stale_report_after_redispatch_keeps_task_yaml(self, watcher: tuple[Watcher, Path]) -> None:
        """Report より後に同じ task_id で差し戻された task YAML は、古い report の配達で動かさない."""
        w, queue = watcher
        d = self._setup(w, queue)
        report = write_report(d, task_id='T1', verify_status='pass')
        os.utime(report, (1000, 1000))
        os.utime(d / 'tasks' / 'worker1.yaml', (2000, 2000))  # 差し戻しで書き直された
        w.report_bridge()
        assert len(queued(w)) == 1
        assert (d / 'tasks' / 'worker1.yaml').exists()
        assert self._archived(d) == []

    def test_unsafe_task_id_stays_in_archive_dir(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = self._setup(w, queue, task='task_id: ../../x\n')
        write_report(d, task_id='../../x', verify_status='pass')
        w.report_bridge()
        assert self._archived(d) == ['worker1_.._.._x.yaml']

    # ---- (ii) resolve_next ----

    def test_later_report_resolves_next_from_archive(self, watcher: tuple[Watcher, Path]) -> None:
        """退避後に同じ task の別 report (再提出・review の書き直し) が来ても次手を解決する."""
        w, queue = watcher
        d = self._setup(w, queue)
        write_report(d, task_id='T1', verify_status='pass')
        w.report_bridge()
        write_report(d, report_id=ID2, task_id='T1', status='failed', verify_status='fail')
        w.report_bridge()
        msgs = queued(w)
        assert len(msgs) == 2
        assert msgs[1].endswith('[NEXT rule=on_fail step=human-inbox assign=dispatcher]')

    def test_resolve_next_prefers_current_then_archive(self, tmp_path: Path) -> None:
        tasks = tmp_path / 'tasks'
        (tasks / 'archive').mkdir(parents=True)
        task = tasks / 'worker1.yaml'
        meta = {'task_id': 'T1', 'verify_status': 'pass'}
        (tasks / 'archive' / 'worker1_T1.yaml').write_text(self.TASK)
        assert resolve_next(task, meta).startswith('[NEXT rule=on_pass step=cross-review')  # 現役が無い
        task.write_text('task_id: T2\n' + TestNextTransition.RULES)  # 次の task で上書き済み
        assert resolve_next(task, meta).startswith('[NEXT rule=on_pass step=cross-review')
        task.write_text('task_id: T1\nnext_on_pass:\n  step: merge\n  assign: dispatcher\n')  # 同じ task の再発注
        assert resolve_next(task, meta) == '[NEXT rule=on_pass step=merge assign=dispatcher]'

    def test_resolve_next_picks_newest_archive_of_the_same_task(self, tmp_path: Path) -> None:
        archive = tmp_path / 'tasks' / 'archive'
        archive.mkdir(parents=True)
        old = archive / 'worker1_T1.yaml'
        old.write_text('task_id: T1\nnext_on_pass:\n  step: old\n  assign: dispatcher\n')
        os.utime(old, (1_700_000_000, 1_700_000_000))
        (archive / 'worker1_T1_20261121000000.yaml').write_text(self.TASK)
        (archive / 'worker1_T1_x.yaml').write_text('task_id: T1_x\n')  # 名前は当たるが別 task
        (archive / 'worker2_T1.yaml').write_text('task_id: T1\n')  # 別 worker
        meta = {'task_id': 'T1', 'verify_status': 'pass'}
        assert resolve_next(tmp_path / 'tasks' / 'worker1.yaml', meta).startswith(
            '[NEXT rule=on_pass step=cross-review'
        )

    def test_resolve_next_keeps_reasons_when_archive_has_nothing(self, tmp_path: Path) -> None:
        tasks = tmp_path / 'tasks'
        (tasks / 'archive').mkdir(parents=True)
        (tasks / 'archive' / 'worker1_T9.yaml').write_text('task_id: T9\n')
        task = tasks / 'worker1.yaml'
        meta = {'task_id': 'T1', 'verify_status': 'pass'}
        assert resolve_next(task, meta) == '[NEXT unresolved reason=task_yaml_missing]'
        task.write_text('task_id: T2\n')
        assert resolve_next(task, meta) == '[NEXT unresolved reason=task_id_mismatch]'

    # ---- (iii) measure_task_cost / check_report_yaml ----

    def test_measure_task_cost_finds_archived_task(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
        import measure_task_cost as mtc  # noqa: PLC0415

        w, queue = watcher
        d = self._setup(w, queue)
        write_report(d, task_id='T1', verify_status='pass')
        w.report_bridge()
        monkeypatch.setattr(mtc, 'QUEUE_ROOT', queue.parent)
        assert mtc.find_task_yaml('pj', 'T1') == d / 'tasks' / 'archive' / 'worker1_T1.yaml'

    def test_measure_task_cost_finds_archived_unsafe_task_id(
        self, watcher: tuple[Watcher, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """SQUAD-361 N1: / や glob の特殊文字を含む task_id も、watchd が退避した名前で見つける."""
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
        import measure_task_cost as mtc  # noqa: PLC0415

        w, queue = watcher
        d = self._setup(w, queue, task='task_id: a/b[1]\n')
        archive = d / 'tasks' / 'archive'
        archive.mkdir()
        (archive / 'worker1_a_b_1_.yaml').write_text('task_id: a_b_1_\n')  # 置き換え後に同じ名前になる別 task
        write_report(d, task_id='a/b[1]', verify_status='pass')
        w.report_bridge()
        monkeypatch.setattr(mtc, 'QUEUE_ROOT', queue.parent)
        found = mtc.find_task_yaml('pj', 'a/b[1]')
        assert found is not None and found.read_text() == 'task_id: a/b[1]\n'

    def test_measure_task_cost_ignores_colliding_archive(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """SQUAD-368 N1: 正規化した名前が当たっても task_id が違えば別 task。無ければ None を返す."""
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
        import measure_task_cost as mtc  # noqa: PLC0415

        archive = tmp_path / 'queue' / 'projects' / 'pj' / 'tasks' / 'archive'
        archive.mkdir(parents=True)
        (archive / 'worker1_a_b_1_.yaml').write_text('task_id: a_b_1_\n')  # a/b[1] と同じ名前になる別 task
        (archive / 'worker1_a_b_1__20261121000000.yaml').write_text('task_id: a_b_1_\n')
        monkeypatch.setattr(mtc, 'QUEUE_ROOT', tmp_path)
        assert mtc.find_task_yaml('pj', 'a/b[1]') is None  # 衝突
        assert mtc.find_task_yaml('pj', 'missing') is None  # 不在
        assert mtc.find_task_yaml('pj', 'a_b_1_') == archive / 'worker1_a_b_1_.yaml'

    def test_check_report_yaml_finds_archived_task(self, watcher: tuple[Watcher, Path]) -> None:
        """退避後に report を検査しても verify: の有無を判定でき、verdict の裏取りを飛ばさない."""
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
        from check_report_yaml import check_report_yaml  # noqa: PLC0415

        w, queue = watcher
        d = self._setup(w, queue, task='task_id: T1\nverify:\n  commands:\n    - "pytest -q"\n')
        p = write_report(d, task_id='T1', worker='worker1', verdict_path='""', assumptions='none')
        w.report_bridge()
        assert not (d / 'tasks' / 'worker1.yaml').exists()
        [item2] = [r for r in check_report_yaml(p) if r.item == 2]
        assert item2.status == 'NG'  # verify: があるのに verdict_path が空 (WARN で素通りしない)

    # ---- (i) keep_context の差し戻し ----

    def test_keep_context_followup_after_archive(self, watcher: tuple[Watcher, Path]) -> None:
        """退避後に Dispatcher が keep_context: true の続きを書いても、assign と次の退避が成り立つ."""
        w, queue = watcher
        d = self._setup(w, queue)
        write_report(d, task_id='T1', verify_status='pass')
        w.report_bridge()
        followup = d / 'tasks' / 'worker1.yaml'
        assert not followup.exists()  # 書き手は Read 無しで新規 Write できる
        followup.write_text('task_id: T1-fix\nagent: claude\ncontext:\n  keep_context: true\n')
        squad_bin = Path(__file__).resolve().parent.parent / 'bin' / 'squad'
        r = subprocess.run(
            [str(squad_bin), 'assign', 'w1', str(followup), '--dry-run'],
            capture_output=True,
            text=True,
            env={**os.environ, 'SQUAD_SESSION': 'scratch-s'},
            check=False,
        )
        assert r.returncode == 0, r.stderr
        assert '--keep-context' in next(ln for ln in r.stdout.splitlines() if ln.startswith('[assign] cmd:'))
        write_report(d, report_id=ID2, task_id='T1-fix', verify_status='pass')
        w.report_bridge()
        assert self._archived(d) == ['worker1_T1-fix.yaml', 'worker1_T1.yaml']

    def test_keep_context_redispatch_with_same_task_id(self, watcher: tuple[Watcher, Path]) -> None:
        """同じ task_id で差し戻した 2 回目の task YAML も、1 回目を上書きせずに退避する."""
        w, queue = watcher
        d = self._setup(w, queue)
        write_report(d, task_id='T1', verify_status='pass')
        w.report_bridge()
        second = 'task_id: T1\ntitle: fix\ncontext:\n  keep_context: true\n'
        (d / 'tasks' / 'worker1.yaml').write_text(second)
        write_report(d, report_id=ID2, task_id='T1', verify_status='pass')
        w.report_bridge()
        names = self._archived(d)
        assert names[0] == 'worker1_T1.yaml' and len(names) == 2
        assert (d / 'tasks' / 'archive' / names[0]).read_text() == self.TASK
        assert (d / 'tasks' / 'archive' / names[1]).read_text() == second

    # ---- 再起動しても再実行しない ----

    def test_restart_leaves_nothing_to_rerun(self, watcher: tuple[Watcher, Path], tmp_path: Path) -> None:
        """配達後に watchd / worker が再起動しても、完了済み task を通知・再実行させない."""
        w, queue = watcher
        d = self._setup(w, queue, n=4, task='task_id: R1\n')
        (d / 'reports' / 'worker4_review.yaml').write_text('task_id: R1\nverdict: approve\n')
        w.report_bridge()
        # 再起動した W4 が読む tasks/worker4.yaml はもう無い
        assert not (d / 'tasks' / 'worker4.yaml').exists()
        w2 = Watcher(cfg=w.cfg, tmux=FakeTmux('testsess'))  # watchd の再起動
        w2.sleep = lambda _s: None
        w2.cfg.stall_cycles = 1
        w2.refresh_owned_projects()
        w2.tmux.captures['testsess:w4'] = ['idle screen']
        w2.report_bridge()
        w2.check_workers()
        w2.check_workers()
        assert 4 not in w2._pending  # noqa: SLF001 実行中の task として扱わない (区切り・RESUME の対象にしない)
        assert w2.tmux.sent == []
        assert len(queued(w2)) == 1  # 配達済みの review を再通知しない (1 件は最初の配達分)
        assert not [e for e in w2.nq.unacked() if '停止' in e['message']]
        assert not (d / 'tasks' / 'worker4.yaml').exists()  # 退避を戻さない


class TestStallAndBudgetEventFields:
    """mutation テストで生き残った変異を落とす (#161).

    既存のテストは通知の本文だけを見ていて、source・project・dedupe_key や、worker 1 以外の検知、
    境界の値を確かめていなかった。
    """

    @staticmethod
    def _stall_events(w: Watcher) -> list[dict]:
        return [e for e in w.nq.unacked() if e['source'] == 'stall']

    @pytest.mark.parametrize('n', [1, 2, 3, 4])
    def test_stall_event_names_worker_project_and_task(self, watcher: tuple[Watcher, Path], n: int) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / f'worker{n}.yaml').write_text('task_id: T1\n')
        w.cfg.stall_cycles = 1
        w.refresh_owned_projects()
        w.tmux.captures[f'{w.cfg.session}:w{n}'] = ['idle screen']
        w.check_workers()
        w.check_workers()
        [e] = self._stall_events(w)
        assert (e['project'], e['priority'], e['dedupe_key']) == ('pj', 'low', f'stall:pj:{n}:T1')
        assert f'約{w.cfg.interval * w.cfg.stall_cycles}s' in e['message']

    def test_stall_renotifies_only_after_resume_cycles_of_activity(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        (d / 'tasks' / 'worker1.yaml').write_text('task_id: T1\n')
        w.cfg.stall_cycles = 1
        w.cfg.stall_resume_cycles = 2
        w.refresh_owned_projects()
        pane = f'{w.cfg.session}:w1'

        def run(*screens: str) -> int:
            for s in screens:
                w.tmux.captures[pane] = [s]
                w.check_workers()
            events = self._stall_events(w)
            for e in events:
                w.nq.ack(e['event_id'])
            return len(events)

        assert run('a', 'a') == 1  # 停止を 1 回通報
        assert run('b', 'b', 'b') == 0  # 動いたのは 1 サイクルだけ: 再通報しない
        assert run('c', 'd', 'd', 'd') == 1  # 2 サイクル動いた後の停止は再通報する

    @staticmethod
    def _budget_events(w: Watcher) -> list[dict]:
        return [e for e in w.nq.unacked() if '[BUDGET' in e['message']]

    @staticmethod
    def _task(d: Path, seconds_ago: float, budget: int, fmt: str = '%Y-%m-%dT%H:%M:%S+00:00') -> None:
        created = time.strftime(fmt, time.gmtime(time.time() - seconds_ago))
        (d / 'tasks' / 'worker1.yaml').write_text(
            f'task_id: T1\ncreated_at: "{created}"\nmax_wall_clock_min: {budget}\n'
        )

    @pytest.mark.parametrize(
        ('seconds_ago', 'budget', 'fmt', 'notified'),
        [
            (30 * 60 + 5, 30, '%Y-%m-%dT%H:%M:%S+00:00', True),  # ちょうど予算の分数で通知する
            (29 * 60 + 5, 30, '%Y-%m-%dT%H:%M:%S+00:00', False),
            (2 * 60 + 5, 1, '%Y-%m-%dT%H:%M:%S+00:00', True),  # 予算 1 分も有効
            (45 * 60, 30, '%Y-%m-%dT%H:%M:%SZ', True),  # 末尾 Z の UTC も読む
            (100 * 60, 61, '%Y-%m-%dT%H:%M:%S+00:00', True),  # 分は 60 秒で数える
        ],
    )
    def test_budget_boundaries(
        self, watcher: tuple[Watcher, Path], seconds_ago: float, budget: int, fmt: str, notified: bool
    ) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        self._task(d, seconds_ago, budget, fmt)
        w.refresh_owned_projects()
        w.check_workers()
        events = self._budget_events(w)
        assert len(events) == int(notified)
        if notified:
            e = events[0]
            assert (e['project'], e['source'], e['dedupe_key']) == ('pj', 'budget', 'budget:pj:1:T1')
            assert '[BUDGET project=pj worker=1 task_id=T1]' in e['message']

    def test_budget_falls_back_to_task_file_mtime(self, watcher: tuple[Watcher, Path]) -> None:
        w, queue = watcher
        d = make_project(queue, 'pj', session='testsess')
        task = d / 'tasks' / 'worker1.yaml'
        task.write_text('task_id: T1\nmax_wall_clock_min: 30\n')
        old = time.time() - 45 * 60
        os.utime(task, (old, old))
        w.refresh_owned_projects()
        w.check_workers()
        assert len(self._budget_events(w)) == 1
