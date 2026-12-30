# 主なコンポーネント、squad CLI、squad graph

README から移した、ファイルごとの役割の詳細表、`squad` CLI、`squad graph` の説明。

| ファイル | 役割 |
|---|---|
| `start.sh` / `stop.sh` | tmux session の起動・終了 |
| `watch.sh` | 常駐監視デーモン。report 検知→Dispatcher 自動通知、承認プロンプト自動応答、停止 worker 検知、Issue/PR/CI の低頻度 discovery、merge 済み worktree の GC |
| `scripts/notify-worker.sh` | Dispatcher → Worker への通知を timing 込みでラップ（`/clear` `/model` `/new` 後の待ち時間を吸収） |
| `scripts/ci-watch.sh` | `gh` の JSON だけで対象 PR の CI 失敗・ハングを検知し、失敗時のみ `scripts/pi-log-triage.sh` にログ一次切り分けを依頼して `queue/_inbox.md` に追記する（検知自体に LLM は使わない） |
| `scripts/pi-log-triage.sh` | ログ 1 本を pi (local vLLM) に読ませ、根拠付きの一次切り分け YAML を返す薄いラッパー |
| `scripts/hooks/on-event.sh` | Claude Code hook。Stop/Notification 等のイベントを `squad/state/<worker>.json` に即時反映 |
| `bin/squad` | `squad` コマンドの入口。start / stop / status / attach / log / root は自分で処理し、ls / assign / dashboard / ledger / notify / graph / trace は `squad/squad.py` に渡す。`squad status` はセッションと watcher の状態、worker の状態は `squad ls` |
| `squad/squad.py` | worker 状態確認・タスク割当・dashboard 生成用の軽量 CLI (stdlib only) |
| `squad/graph.py` | task / report YAML から探索グラフの派生索引 `queue/.graph.db` を作る (`squad graph sync / why / show / status`)。つなぎ方は下の「squad graph」 |
| `squad/trace_search.py` / `squad/mask.py` | worker の Claude Code transcript を横断検索する `squad trace search / get`。出力は `pi-log-triage.sh` と同じ規則で secret をマスクする |
| `instructions/dispatcher.md` / `worker.md` / `worker-codex.md` / `worker-qwen.md` | 各エージェントの役割定義。Claude には `--append-system-prompt`、Codex (W4) には同等フラグが無いため初期プロンプトとして渡す。`worker-qwen.md` は Opencode worker への追加指示 |
| `queue/projects/<project>/` | PJ 単位のタスク/報告 YAML 置き場 |
| `dashboard.md` / `dashboards/<project>.md` | 全体 index / PJ 別の進捗ダッシュボード |
| `.claude/agents/dashboard-updater.md` | report 受領後に dashboard.md / dashboards/<pj>.md を更新するサブエージェント (haiku) |
| `.claude/agents/task-yaml-author.md` | Dispatcher が worker への task YAML を生成する際に使うサブエージェント定義 |
| `.claude/agents/verifier.md` | worker の実装完了後、`verify:` ブロックを独立検証するサブエージェント定義 |
| `.claude/agents/code-quality-reviewer.md` | cross-review で worker が呼ぶ、保守性の観点の読み取り専用レビュー (合否は出さない) |
| `.claude/agents/thermo-nuclear-review.md` | 監査タスクで worker が呼ぶ、セキュリティと正しさの読み取り専用監査 (合否は出さない) |

`queue/templates/task.yaml` 等に登場する `{WORK_DIR}` プレースホルダは、各リポジトリの
checkout / git worktree を置く親ディレクトリ（`{SQUAD_ROOT}` の親ディレクトリに相当）を指す。
詳細は `.claude/agents/task-yaml-author.md` を参照。

## squad CLI

```bash
cd squad && make install     # ~/.local/bin/squad に bin/squad のシンボリックリンク
squad ls                     # 全 worker の状態一覧 (busy/idle/permission_wait/...)
squad assign w1 <task.yaml>  # task YAML を読み notify-worker.sh 経由で通知
squad dashboard              # worker 状態表を Markdown で出力
```

daemon 系（report 検知・停止検知・自動承認）は `watch.sh` が担当し、`squad` は
インタラクティブな単発操作（状態確認・割当・dashboard 生成）に専念する。
宛先は `<session>:w1` 形式の window 名 ([setup.md](setup.md) の tmux 構成)。

## squad graph

`squad graph sync` は task / report YAML から `queue/.graph.db` (sqlite3, 派生索引) を毎回作り直す。
正本は YAML のままで、DB を消しても sync で戻る。

- ゴールは task の `context.parent_issue` で決まる (#88)。番号、`#N`、Issue の URL、`owner/repo#N` を
  同じ Issue として正規化する (project と同名の repo は project の Issue)。カンマ区切りは最初の Issue。
- `parent_issue` が無い task は、`pr_url`、`task_id` の参照、レビュー元などの手がかりで他の task と
  つなぐ。つないだ task には `derived_from` の辺を張る。Issue が違う task 同士には張らない。
- 状態 (running / blocked / done / verified など) の判定は sync が DB に入れる。`squad graph status` は
  その値を出す。
