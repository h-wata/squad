# ruff: noqa: CPY001
"""bin/tmux-guard/tmux が -L / -S の無い kill-server だけを止めることを確かめる.

本物の tmux の代わりに、受け取った引数を表示するだけの tmux を PATH の後ろに置く。
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest

REPO = Path(__file__).resolve().parent.parent
GUARD_DIR = REPO / 'bin' / 'tmux-guard'


def _run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    fake = tmp_path / 'real'
    fake.mkdir(exist_ok=True)
    (fake / 'tmux').write_text('#!/bin/sh\necho "real: $*"\n')
    (fake / 'tmux').chmod(0o755)
    env = {**os.environ, 'PATH': f'{GUARD_DIR}:{fake}:/usr/bin:/bin'}
    return subprocess.run(['tmux', *args], env=env, capture_output=True, text=True, check=False)


@pytest.mark.parametrize(
    'args',
    [
        ('kill-server',),
        ('kill-ser',),
        ('-f', '/dev/null', 'kill-server'),
        ('-u', 'kill-server'),
        ('new-session', '-d', ';', 'kill-server'),
    ],
)
def test_kill_server_without_socket_is_refused(tmp_path: Path, args: tuple[str, ...]) -> None:
    r = _run(tmp_path, *args)
    assert r.returncode == 1
    assert 'real:' not in r.stdout
    assert '-L' in r.stderr


@pytest.mark.parametrize(
    'args',
    [
        ('-L', 'review', 'kill-server'),
        ('-Lreview', 'kill-server'),
        ('-S', '/tmp/s', 'kill-server'),
        ('send-keys', '-t', 'kioku:w1', '-l', 'kill-server'),
        ('list-sessions',),
        (),
    ],
)
def test_other_commands_reach_real_tmux(tmp_path: Path, args: tuple[str, ...]) -> None:
    r = _run(tmp_path, *args)
    assert r.returncode == 0
    assert r.stdout == f'real: {" ".join(args)}\n'
