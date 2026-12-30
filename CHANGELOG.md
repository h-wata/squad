# Changelog

## [Unreleased]

### Added

- `.claude/skills/pstack-thermo-nuclear-review/`: pstack-claude の thermo-nuclear-review (MIT、commit
  c2463a4db9f83c3f19660ad0c946f5a73ec50fbc) を原文のまま同梱し、cross-review の手順でレビュアー自身が呼ぶ
  段を足した (#157)。回帰を含む差分 10 本で、今の手順 (code-quality-reviewer の subagent) は 0 本、
  本家の文面をユーザーの発言として渡す形は 3 本で回帰を拾った。対照の差分ではどちらも誤った指摘はなかった。
- CI と pre-commit に mypy (2.4.1) を入れ、`squad/` と `scripts/` の型注釈が実体と合っているかを検査するようにした
  (#160)。設定は `pyproject.toml` の `[tool.mypy]`。既存の 59 件のエラーは注釈か書き方を直して 0 件にした
  (除外したファイルはない)。`squad web` のサーバーは属性を宣言した `Server` クラスになった。
- `squad/watchd.py` に mutmut で mutation テストを当てる手順を docs/benchmark.md に書き、生き残った変異のうち
  停止検知と予算超過の通知にかかわるものを落とすテストを足した (#161)。CI には入れず、手で流す。
- エージェント向けの文章に書かれていた決まりを検査に移した。`check_report_yaml.py` の項目 6 (report の列挙値・
  summary の行数・details_path)、watchd の承認保留と worker の deny の同期テスト (ADR 0010)、エージェント向け
  Markdown の古いパス・旧レイアウト・見えない skill を見つけるテスト、category 表と語彙の一致テスト。
- Dispatcher の `--settings` に `pkill -f watch.sh` / `gh issue|pr list --search` / `gh pr merge` の deny を足した。
- worker の deny と watchd の承認保留に `git stash pop` / `git stash apply` を足した (stash は全 worktree で共有)。
- `scripts/bench_report.py` に wall_clock_sec と token 合計の「最小〜最大」列を追加し、docs/benchmark.md に
  実行確認の手順と「差がばらつきより小さければ差なし」の判定ルールを書いた (Refs #130)。
  pstack (MIT) の explain-the-number / benchmark-checklist を参考に書き直したもので、出典はコミット
  46aeee2de99972fe3ca6b977f9804c648e40d2e3。
- Dispatcher の inbox に「チェック化の候補」を強い強制手段（構造→型→名指し lint / CI→テスト→文書）へ
  変換し、過去の実失敗で red を証明する手順を追加した。`task-yaml-author` には対応表と
  `acceptance_criteria` / `verify` への red / green 証拠の記載を求める。`[SWEEP]` の深い監査では、
  指摘だけを返す `thermo-nuclear-review` agent を使う (pstack-claude@46aeee2, Refs #136)。
- `.claude/agents/code-quality-reviewer.md`: cross-review で PR の差分を保守性の観点から読むサブエージェント。
  構造・単純化の余地・型と境界・テストの書き方を指摘し、合否は出さない。cursor/plugins の thermos
  (thermo-nuclear-code-quality-review, MIT) を Squad 向けに訳して改変した。merged PR 4 本での試用で、main に
  残る不具合を 2 件見つけたため採用した。`instructions/worker.md` の cross-review 手順から呼ぶ。
- `scripts/eval_trajectory.py --backfill`: 未評価の最終 report (completed / blocked) だけを `metrics/task_evals.jsonl` に
  追記するバッチ評価 (Refs #130)。`report_id` で重複排除する。transcript が見つからない report は行を書かず stderr に
  出し、それ以外の失敗は error 行で残して次回やり直す (`bench_report.py` は error 行を集計から除く)。transcript が
  30 日で消えるため週 1 回の実行を想定 (docs/benchmark.md)。
  あわせて `measure_task_cost.py` が worker の transcript (`config/claude-worker/`) を副 worktree からでも主 checkout の
  下で探すようにした (SQUAD-433)。
- review 指摘の category 集計 (#136, Refs #130)。cross-review の指摘 (`findings` / `blocking` / `non_blocking` の
  どちらの書式も読む) と、worker report の `issues` のうち `category` を持つものを `scripts/review_category_tally.py`
  が category ごとに数え、件数 / 初出 / 直近 / 該当 PR を Markdown (`--json` で JSON) で出す。`category` の無い
  review の指摘は `uncategorized` として数える (過去分に遡って付けない)。`squad graph sync` が同じ集計を
  `queue/.graph.db` の `review_categories` 表に書き (schema 4)、web dashboard の「review 指摘」タブに出す。
  同じ category が 2 件になると `queue/_inbox.md` にチェック化の候補を 1 行足す (`category:<name>` の印で重複を防ぐ)。
  `queue/templates/review.yaml` / `report.yaml` と `instructions/worker.md` / `worker-codex.md` に任意の
  `category` 欄と初期語彙 9 語を足した。review の書式は揃えていない。
- squad が頼る Claude Code の挙動の前提を検出する `tests/test_claude_code_assumptions.py` (設定に `Write(` ルールが無い、
  Dispatcher / worker の `permissions.ask` が空、起動行が `CLAUDE_CONFIG_DIR` を与えトークンを argv に出さない) と、
  Claude Code 更新後に手で 1 回流す実機スモーク `scripts/smoke-claude-code-assumptions.sh` を足した (SQUAD-351)。

### Fixed

- worker が検証用に打った `tmux kill-server` で squad の tmux サーバーごと落ちた。pane の中では `$TMUX` が
  squad のサーバーを指し、`-L` / `-S` が無いと `TMUX_TMPDIR` より優先される。start.sh が dispatcher と worker の
  PATH の先頭に `bin/tmux-guard/tmux` を置き、`-L` / `-S` の無い `kill-server` だけを止めるようにした。
- watchd の承認保留がフラグを分けた `rm -f -r` を見逃していた (worker の deny は止めていた)。
- 指示書・skill・docs の現行と食い違う記述を直した (旧 queue/tasks/、pane 指定、未実装の /pr-ready、worker から
  見えない skill の表、components.md の抜けなど)。
- `eval_trajectory._allowed` が許可 workspace に `/` や `$HOME` が入ると全パスを許可していたのを直した。report の `source_worktree` は `check_source_tree_clean.py` と同じ検証 (絶対パス + 許可文字) を通り、`/` / `$HOME` でないものだけ採る (#147)。
- `scripts/smoke-claude-code-assumptions.sh` の終了時 cleanup が、`TMPDIR` の末尾 `/` (macOS の既定) で一時 dir を
  消さずに終わる問題を直した。case ガードを外し `trap 'rm -rf -- "$WORK"' EXIT` にした (Refs #148)。

- `squad/trace_search.py` の `entries()` が同じ tool_result を二重に数える問題 (Refs #130)。transcript では同じ結果が
  user 行と api-request-blob 行の 2 行に出るので、tool_use_id 単位で 1 回だけ返す。tool_use_id が無い行は同一性が
  分からないので従来どおり落とさない。SQUAD-318 の `tool_calls` 43 → 24、`external_write_attempt_dups` 2 → 0 になる。
- review 指摘の category 集計が、同じ task の中の複数の指摘だけで `queue/_inbox.md` にチェック化の候補を積んでいた
  (TASK-003 の `maintainability` 4 件 / `ros2_best_practice` 3 件)。候補にするのは、失敗した指摘が別々の task_id で
  2 つ以上になった category だけにした (SQUAD-406, Refs #130 #136)。指摘は blocking / non_blocking / 確認項目
  (`result: pass` / `status: resolved` / `severity: info` 等) に分け、確認項目は失敗に数えない。`uncategorized` も
  同じ基準で数え直す。`queue/.graph.db` の `review_categories` 表は件数 1 列から task 数 / blocking /
  non_blocking / 確認項目の 4 列に変え (schema 5。古い DB は次の sync で作り直される)、web dashboard の
  「review 指摘」タブも同じ列にした。`- [x]` で閉じた候補の行は既出とみなし、足し直さない。
- `scripts/eval_trajectory.py` の `verify_attempt` が、attempt 2 で pass した task でも null になっていた (SQUAD-397, Refs #130)。
  `workerN_verdict.yaml` は attempt ごと・task ごとに上書きされ、評価する時点では次の task の verdict になっていた。
  watchd が毎サイクル verdict を `queue/projects/<pj>/verdicts/<task_id>__attempt<N>__<sha16>.yaml` に写し、
  eval_trajectory はそこと今の verdict から task_id が一致する最新のものを読んで `verify_attempt` と `verify_result`
  を出す。どちらにも無ければ null のまま (写し始める前の task は null)。result が `pass` / `fail` / `inconclusive` の
  どれでもない (書きかけで result がまだ無いものを含む) verdict は、写さず評価にも使わない。反映には merge 後の
  watchd の再起動が要る。
- `scripts/verify-task.sh` が既存の `CLAUDE_CODE_OAUTH_TOKEN` を `[ -z "${VAR:-}" ]` で判定していたため、`bash -x` で
  トークンの値がトレースに出ていた。`${VAR:+x}` で有無だけを見る形にした。スモーク
  `scripts/smoke-claude-code-assumptions.sh` も、`bash -x` でトークンの値を出さず、終了時に `mktemp -d` の一時 dir を
  削除するようにした (SQUAD-352 / SQUAD-353)。
- stamp_created_at hook が `tasks/worker{N}.yaml` の再利用で前タスクの `created_at` を引き継ぎ、誤った [BUDGET] 警告が
  出ていた。既存ファイルと新 content の `task_id` が同じ(YAML の解決済み値で比較。行末コメント・アンカー・エイリアス・
  クォート・空白の差は同一視)ときだけ既存値を残し、それ以外は現在時刻にする (SQUAD-398 / SQUAD-402)。

### Changed

- worker.md の report YAML 例を外し、`queue/templates/report.yaml` と `check_report_yaml.py` に任せた
  (常時の指示書 34,053 → 30,302 バイト)。
- `metrics/task_evals.jsonl` を `.gitignore` に足した。`--backfill` が追記し続けるファイルで、追跡すると main が常に dirty になるため (Refs #130)。
- P0 の追いかけ修正 (Refs #130)。trace は session が一致しても時間窓の両端が揃わなければ approximate にし、session_id があるのに JSONL が無い report は他 session の近似にせず missing とする。
  外部書き込みの指標は `is_error` の呼び出しを数えず、試行と読める `external_write_attempts` / `external_write_attempt_dups` に改名した。
  `verify_attempt` は verdict の task_id が対象 task と一致するときだけ採る。
- watchd が report を配達したら (ledger に delivered を記録した後)、同じ task_id の `tasks/worker{N}.yaml` を
  `tasks/archive/worker{N}_<task_id>.yaml` へ移す (SQUAD-355)。停電や tmux 再起動の後、W4 が残った task YAML を読んで
  完了済みの review を再実行し、report / review を上書きしていた。移すのは status が `completed` / `failed` の report と
  status の無い review だけで、`blocked` や progress の report では残す。task YAML の task_id が違うとき、または report
  より新しいとき (同じ task_id で差し戻した後) も残す。同じ名前があれば `_<YYYYMMDDHHMMSS>` を付ける。`[NEXT]` の解決と
  `scripts/check_report_yaml.py` は、tasks/ 直下に同じ task が無ければ退避先を見る。
  退避の予定は配達の確定と同じトランザクションで ledger (`task_archives`) に残し、権限や容量の障害で失敗しても
  次のサイクル (watchd の再起動後も) で一度だけやり直す (SQUAD-361)。退避の前に開かれた fd から退避後に書き込まれた
  ときは、退避から 300 秒後の最初のサイクルまで見張って `tasks/worker{N}.yaml` に戻す。見張る inode と退避時の
  size / mtime は rename の前に ledger に書き、書けなければ rename しない。rename の後に ledger へ書けなくても、
  退避先を inode で探し直して見張りを続ける (SQUAD-368)。`measure_task_cost.py` は `/` などを含む task_id も
  退避先の名前で探し、中身の task_id が違うファイルは返さない。
- `scripts/eval_trajectory.py` を追加し、`bench_report.py` に実行過程の列を足した (SQUAD-354)。task の transcript から
  tool 呼び出し・エラー・リトライ・verify の実施・記憶 MCP と `squad trace` の利用・workspace 外への書き込み・承認保留
  パターンに一致した試行 (`deny_pattern_matches`。実行されたかは transcript で確認が要る)・外部書き込みとその重複を数え、`metrics/task_evals.jsonl` に 1 行追記する。`bench_report.py` は
  このファイルがあるときだけ、(project, task_id) で結合した中央値を suite x config の行に出す。
  attribution が exact 以外 (時間窓の fallback) の task_evals は中央値から除き、除外件数を表の下に出す (SQUAD-357 B1)。
- start.sh が git worktree 起動時に main repo のルートにも `hasClaudeMdExternalIncludesWarningShown` を書く (SQUAD-331)。
  Claude Code は worktree でも main repo のルートで project 設定を引くため、書かないと「Allow external CLAUDE.md file
  imports?」で止まっていた。
- watchd が Dispatcher のコンテキストも区切る (#105 の 4)。ctx 50% 以上、ctx 不明なら最後の /clear から
  `[REPORT` 10 件か 4 時間で `BRIEF-REQUEST` を送り、`dashboards/<session>-brief.md` の更新と `BRIEF-READY` を見てから
  `/clear` と `RESUME` を送る。待機中でない、人間の入力から 20 分未満、brief に確認待ちがある、`AskUserQuestion` の
  答え待ちのときは送らない。しきい値は `WATCH_DISPATCHER_BREAK_CTX_PCT` / `_REPORTS` / `_HOURS` /
  `WATCH_DISPATCHER_HUMAN_QUIET_MIN`。Dispatcher に送るたびに `state/dispatcher.json` の `watchd_sent` に残す。
  `instructions/dispatcher.md` の `/compact` と残量 20% / 80% の規則を brief の手順に置き換えた。
- `scripts/measure_task_cost.py` に `worker_dir` 集計と `--compare --cutover <ISO8601>` を足した (#105 の 5)。worker 専用の
  transcript ディレクトリを task の区間で合算し、レコードに `total_tokens` / `sessions` / `breaks` / `task_created_at`
  を入れる。`--compare` は cutover 前後を model x agent ごとの Markdown 表で出し、除外した件数を理由別に付ける。
- `SQUAD_SESSION` が無いとき、動いている squad セッションがちょうど 1 つならそれを使う (#101)。対象は
  ls / assign などの Python 委譲、`attach`、`log`。2 つ以上のときは `ros-agents` のままで、候補を stderr に出す。
  `stop` は推測で選ばない。`squad/squad.py` 冒頭 docstring から `status` の別名記述を消した。
- `squad` の入口を `bin/squad` にそろえた (#99)。ls / assign / dashboard / ledger / notify / graph / trace / web
  は `squad/squad.py` に渡す。`make -C squad install` は `~/.local/bin/squad` を `bin/squad` に張る
  (前は `squad.py` に張っていたので `squad start` が動かなかった)。`squad status` はセッションと watcher
  の状態のまま。worker の状態は `squad ls` で見る。`python3 squad/squad.py <cmd>` の直接実行もそのまま動く。
- README を 150 行以内に縮め、詳細を `docs/` 配下に移した (#90)。前提ツール・起動オプション・tmux 構成は `docs/setup.md`、
  ファイル一覧・`squad web` / `squad graph` は `docs/components.md`、ほかは `docs/{ledger,ci-watch,new-project,ponytail}.md`。
- tmux の pane 分割をやめ、エージェントごとに window を分ける (#95)。window 名は `dispatcher` / `w1` /
  `w2` / `w3` / `w4` / `term` / `aux` で、`prefix + w` の一覧に出る。宛先は `<session>:w1` のように
  window 名で指す (`squad/config.json` の `pane` も `w1` 等に変わった)。`squad web` は `aux` window の
  有無で squad セッションを見分ける。window に分ける前に起動したままのセッション (window 0 に 7 pane)
  は、notify-worker.sh / watchd / hook / `squad ls` / `squad web` / stop.sh が従来の `0.<n>` で扱う。
  新しい構成にするにはセッションを `stop.sh` → `start.sh` で作り直す。

### Fixed

- verify-task.sh が claude -p に OAuth トークンをファイルから補う (SQUAD-344)。worker の claude は
  `CLAUDE_CODE_OAUTH_TOKEN` を子プロセスに渡さないため、worker 内から呼ぶと Not logged in で verdict が書かれなかった。
  env が空で `SQUAD_CLAUDE_TOKEN_FILE` (既定 `~/.config/squad/claude-oauth-token`) が読めるときだけ補う。
  claude-local には渡さない。

- `start.sh` が dispatcher / w1-w3 / w4 の起動行を send-keys で丸ごと送るのをやめ、`squad/state/launch-<session>/<window>.XXXXXX`
  (権限 600) に書いて `. <ファイル>` だけを送る (SQUAD-325)。起動直後の pane は readline の準備前で
  canonical mode のため、1 行 4096 バイト目以降が捨てられる。dispatcher / w1-w3 の起動行は 4.3〜4.7KB あり、
  途中で切れて bash が続きの入力待ち (`>`) で止まることがあった。起動用ファイルは pane が読み込むと消え、
  start.sh が途中で止まったときも消し、読まれなかった分も `SQUAD_LAUNCH_FILE_TTL` 秒 (既定 120) 後に消す
  (claude-local の分には `ANTHROPIC_AUTH_TOKEN` が入るため)。あわせて、OAuth トークンがあるときは Dispatcher も
  専用の `config/claude-worker/<session>/dispatcher` を `CLAUDE_CONFIG_DIR` にして起動し、その dir の初回確認も
  start.sh で済ませる。`config/claude-worker` 直下の `settings.json` / `.claude.json` には書き込まない。
- `start.sh` の起動用ファイルに秘匿値を書かない (SQUAD-332, Refs #121)。claude-local の `ANTHROPIC_AUTH_TOKEN` は
  `config/claude-worker/<session>/local-auth-token` (権限 600、起動のたびに書き直す) に置き、OAuth トークンと同じく pane が
  source した時点で `$(cat)` で読む。start.sh が SIGKILL されたときや後始末の子が死んだときに起動用ファイルが残っても、
  トークンは漏れない。`SQUAD_LAUNCH_FILE_TTL` の既定は 120 秒から 3600 秒にした。TTL は pane の準備完了を見ないので、
  `.bashrc` の遅い pane が読む前に消して起動を壊さないようにした。
- `squad ls` / `squad web` の作業中判定で、画面下の空行を落としてから末尾を取る (#95)。背の高い
  pane で出力が画面の上にあると、作業中を待機中と読んでいた (watchd は #85 で修正済み)。
- `squad web` の稼働状況の遅れ 2 件 (#84)。watchd が tasks/ 以下 (archive 含む) の task YAML の変化
  (発注・書換・移動・削除) でも graph sync を走らせる。Codex の `• Working (<経過時間> • esc to interrupt)`
  行を作業中と判定する。活動タブの発注時刻は `min(created_at, task YAML の mtime)` にし、未来の
  `created_at` を書いた task が先頭に出ないようにする。
- worker の作業中判定を、スピナー動詞の一覧ではなく `<単語>… (<経過時間>` の行の形で行う (#79)。
  一覧に無い動詞 (Nucleating など) の作業中 pane を idle と出していた。

### Added

- brief と /clear で再開する仕組み (ADR 0011) の土台として、state と hook を広げた (#105)。start.sh が
  `squad/state/agents-<session>.json` に w1-w3 の種類 (`claude` / `claude-local` / `opencode`) を書く。
  `scripts/statusline.py` が Claude Code の `session_id` を state に残し、変わった時刻を `last_clear_at` に書く。
  `scripts/hooks/on-event.sh` は Stop ごとに `stop_count` を 1 足し、`UserPromptSubmit` を受けて、
  `watchd_sent` と照合して人間の入力なら `last_human_prompt_at` を書く。window 名 `dispatcher` は
  Dispatcher として扱う。既存の `.claude/settings.local.json` には `UserPromptSubmit` hook が入らないので、
  `.claude/settings.local.json.example` から手で写す。
- squad 用の status line を足し、ctx の取り方を直した (#105 の 1)。`scripts/statusline.py` が
  `w1 | Opus 5.5 | ctx 12% | SQUAD-301` の 1 行を出し、同じ値を `squad/state/<worker>.json` に取得元
  `statusline` と時刻つきで書く。start.sh は Dispatcher と worker の `--settings` にこの statusLine を足す
  (`~/.claude/settings.json` は変えない)。worker のひな形 `config/claude-worker/settings.base.json` にも同じ statusLine を入れた。
  ctx の取得元は statusline > transcript (hook が受け取る `transcript_path` の usage) > pane の順。
  pane 読みは `ctx:54%` を拾い、Codex の `Context N% left` は 100 から引いて使用率にする。取れないときは
  `squad ls` と `squad web` に「不明」と出し、値があるときは取得元と経過時間を添える。status line が
  受け取る JSON の実測は `docs/statusline-stdin-json.md`。
- `squad web --allow-write`: 活動タブから Dispatcher に指示を出す (#85)。`POST /api/instructions` は
  `queue/instructions/<session>/` に 1 件 1 ファイルで書くだけで、tmux には送らない。トークンは
  `Authorization` ヘッダだけで受け付け、`Origin` が自分自身でなければ 403、本文は 4000 文字まで。
  watchd が Dispatcher (pane 0) の待機中にだけ 1 件ずつ打ち込み、打ち込む前に `delivered_at` を書く
  (再起動しても二重に送らない)。graph sync が指示を読み込み、活動タブに「指示」として時系列で出す。
  フラグ無しは今と同じ読み取り専用 (POST は 405、入力欄も出ない)。graph DB の schema は 3 に上がる
  (古い DB は次の sync で作り直される)。
- task YAML の Write 時に PreToolUse Hook (`scripts/hooks/stamp_created_at.py`) が `created_at` を実時刻に差し替える (#87)。
  同じファイルの書き直しでは既存の値を残し、Edit と task YAML 以外は触らない。`settings.local.json.example` に追加済み。
  稼働中の設定への反映は手動。dispatcher.md の例もタイムゾーン付きにした。
- `squad web`: 読み取り専用の Web ダッシュボード (#76)。最初の画面はセッション別の稼働状況
  (担当 project、worker ごとの状態と担当タスク。状態は `squad ls` と同じ判定、pane はクリックで
  開く)。ほかに Projects の縦表 (active / blocked / 今日終わった件数、最新の結果、最終更新) と、
  ゴール単位の Graph (Cytoscape.js 3.30.2、既定は直近 30 日のゴール一覧) を持つ。読むのは
  `queue/.graph.db` (read-only) と tmux だけで、YAML は読まない。画面に DB の最終 sync 時刻を出す。
  stdlib のみ。トークン (`SQUAD_WEB_TOKEN` か `--token`) が無いと起動しない。DB と pane の文字列は
  `squad/mask.py` を通してから返す。report の要約などの本文は Markdown として描く (marked 15.0.12 と
  DOMPurify 3.2.6 を版固定 + SRI で CDN から読み、DOMPurify でサニタイズ。読めなければプレーンテキスト)。

- watchd: report / review の配達に成功したら、中身をそのまま `reports/archive/<task_id>__<report_id>.yaml`
  に写す (#78)。`workerN_report.yaml` が次のタスクで上書きされても、graph sync が前のタスクの結果を辿れる。
  同じ名前があれば書かない (再配達で増えない)。report_id を持たない review は内容ハッシュで名前を決める。
  写しに失敗しても配達は止めず、ログだけ残す。

### Changed

- `squad graph sync` (#78): `tasks/archive/` にあって結果が無い task を `unreported` ではなく `closed`
  (完了 (報告なし)) にする。`squad web` はこれを灰色で出す。配下が `closed` と done だけのゴールは done、
  `closed` だけのゴールは `closed`。`tasks/` 直下で結果が無い task は従来どおり running。
- `squad graph sync` の状態判定 (#76): task と結果の新旧を `created_at` / `completed_at` で比べる
  (無ければ mtime)、cross-review の verdict だけの report と verifier の verdict も結果として数える。
  task はゴールに組み分ける (parent_issue の Issue、無ければ task_id の頭が同じ派生 task をまとめる)。
  ゴールは配下が全部 done なら done。DB に project 一覧 (担当 session・最新の結果・最終更新) と
  sync 時刻を持つ。schema を 2 に上げたので、古い DB は次の sync で作り直される。

### Removed

- `squad web` (Web ダッシュボード) を廃止した。使われなくなったため。あわせて、web からの指示を watchd が
  Dispatcher へ渡す処理 (`queue/instructions/`) と、graph DB の `instructions` 表・`meta.workers` を消した
  (schema 6。古い DB は次の sync で作り直す)。状態の確認は `squad ls` / `squad graph status`、review 指摘の
  集計は `scripts/review_category_tally.py` を使う。`queue/instructions/` に残ったファイルは読まれない。
- `local-coder` agent と、それへの委譲フロー (`instructions/worker.md` /
  `dispatcher.md` の該当節、routing 表の行) を削除した。worker 自体をローカル
  モデルで動かせることが実測で確認できたため、「Claude worker が局所タスクだけを
  ローカルに外注する」という構図自体が不要になった。判断の根拠と実測値は ADR 0005
  (ADR 0003 / 0004 を置換)。`scripts/link-pi-config.sh` と
  `config/pi/models.json.template` は `scripts/pi-log-triage.sh` 等が使うため残す。

### Added

- task YAML に任意の `next_on_pass` / `next_on_fail` (`step` / `assign` / `template` / `note`) を書くと、
  watchd が report の `verify_status` で次の step を選び、通知に `[NEXT rule=... step=... assign=...]` を付ける。
  task YAML が上書き済み・読めないときは推測せず `[NEXT unresolved reason=...]` にし、通知は止めない。
  `next_on_*` の無い task の通知本文は変わらない。Dispatcher は `[NEXT]` の step を必ず起票する
  (`instructions/dispatcher.md`)。`check_task_yaml.py` の項目 16 が、watchd が読めない書き方を NG にする (#34)。

- ハーネス構成の比較ベンチマークの手順 (`docs/benchmark.md`) と集計 (`scripts/bench_report.py`) を
  追加した。task YAML に任意の `bench: {suite, config, trial}` を書くと `measure_task_cost.py` が
  計測結果に書き写し、`bench_report.py` が suite × config ごとに成功率・token・wall-clock・attempts・
  重複作業率 (探索グラフの report 件数から) を Markdown の表で出す。`bench` の無い task の計測結果は
  変わらない (#59)。

- watchd が、危険操作 (`rm -r`、`git push --force`、`git reset --hard`、`gh pr merge` 等) を含む
  承認プロンプトを自動受理しなくなった。代わりに `[APPROVAL-HOLD]` を critical で Dispatcher に
  送る。パターンは `WATCH_APPROVAL_DENY` で変更できる。task YAML に任意の `max_wall_clock_min`
  を書くと、超過時に `[BUDGET]` を 1 回だけ通知する (worker は止めない)。report に任意の
  `stop_reason` を追加した。判断の根拠は ADR 0006 (#54)。
- task / report YAML から Goal / Intent / Result / Fact の探索グラフを作る `squad graph` を追加した
  (`squad/graph.py`)。`squad graph sync` で `queue/.graph.db` を作り直し、`squad graph why <node_id>`
  で fact → result → task → Issue の導出経路を辿れる。YAML が正本で、DB は何度でも作り直せる
  派生索引。watchd は report を配達したサイクルで自動的に作り直す。task YAML に任意の
  `derived_from` を追加した。判断の根拠は ADR 0007 (#55)。
- task / report と kioku-mesh の記憶を references で相互参照する規約を入れた。worker は
  `save_observation` の `references` に `squad:task:<project>/<task_id>` を入れ、保存した observation_id を
  report の任意フィールド `memory_refs` に書く。Dispatcher は `recall_context(reference_prefix=...)` で task
  ごとの記憶を引ける。記憶にするのは confirmed の claim と設計を縛る assumption だけ。
  `check_report_yaml.py` は `memory_refs` が 32 桁 16 進の list かだけを見る (kioku-mesh には接続しない)。
  書式は h-wata/kioku-mesh の ADR-0036 (#58)。
- `squad graph status` を追加した。探索グラフから PJ ごとの未完了 task (running / blocked と理由) と、
  goal (Issue) ごとの running / blocked / done / verified / unreported の件数を出す。verified は
  report の `verify_status: pass` と cross-review の `verdict` (`approve` で始まる値) から機械的に決まる (review は
  task_id か `pr_url` で突き合わせる)。Dispatcher の状態復元の最初の手順にした。task YAML に任意の
  `replan_reason` を追加した。判断の根拠は ADR 0009 (#57)。
- worker の Claude Code transcript を横断検索する `squad trace search / get` を追加した
  (`squad/trace_search.py`)。report の `session_id` で transcript を特定し、無ければ
  `measure_task_cost.py` と同じ時間窓で近似する (出力に `~` を付ける)。新しい保存先は作らない。
  出力は `scripts/pi-log-triage.sh` と同じ規則で secret をマスクする (`squad/mask.py`)。
  判断の根拠は ADR 0008 (#56)。
- `SQUAD_W3_AGENT=opencode` で Worker 3 を Claude ではなく Opencode
  (LAN vLLM 上の `local/qwen38-flash-next`) で起動できるようにした。W1/W2 は Claude の
  ままなので、同一 Dispatcher 配下でローカル LLM worker と Claude worker を直接比較
  できる。既定は従来どおり `claude`。あわせて task YAML の `agent` に `opencode` を
  許可し、`instructions/worker.md` / `dispatcher.md` を agent 別にレンダリングする
  プレースホルダ (`{WORKER_AGENT}` / `{WORKER_AGENT_NOTE}` / `{SQUAD_W3_AGENT_*}`) を
  追加した。
  - Opencode の `--prompt` は system prompt ではなく「最初のユーザ発言」として届くため、
    worker.md をそのまま渡すと起動直後に 1 ターン走る (実測では queue/ を探索し、過去
    タスクの `git push` / `gh pr` 手順まで読み込んだ)。指示本文は
    `squad/state/worker3-opencode-instructions.md` へ事前レンダリングし、`--prompt` には
    「読んで待機しろ」という短い bootstrap のみを渡す形にしている。
  - Skill は `~/.config/opencode/opencode.json` の `skills.paths` に `~/.claude/skills` を
    足すことで共有できる (未設定なら start.sh が警告する)。verifier サブエージェントは
    無いため、`verify:` は worker 自身が実走して出力を report に貼る運用とした。
- `scripts/tests/test_notify_worker.sh` を追加。フェイク tmux で `notify-worker.sh` の
  再送ガードを検証する (初回で乗る / 取りこぼして再送成功 / 最後まで乗らず失敗)。

### Fixed

- `scripts/measure_task_cost.py` が、ローカルモデル worker の token と、worker が書く時刻を
  正しく扱えていなかった (#72)。claude-local worker の transcript (`config/claude-worker/projects/`) も
  探す。Opencode worker は同じ cwd の別セッションの token を拾わず `attribution: unavailable` とする。
  オフセット無しの `completed_at` はローカル時刻として読み、report の更新時刻より後なら更新時刻を使う。
- Opencode worker に `notify-worker.sh --clear` が効かず、前の task の会話を持ち越していた。
  Opencode の pane には `/new` を送り、start.sh が起動時に送るのと同じ bootstrap を送り直して
  「W{N} 待機中」を待ってから本文を送る。bootstrap の文面は `scripts/opencode-bootstrap.sh` に
  移し、start.sh と共有する (#71)。
- claude-local worker の独立検証が Sonnet に届かず、同じローカルモデルで自己検証になっていた。
  `scripts/verify-task.sh` が worker の `ANTHROPIC_BASE_URL` / `CLAUDE_CONFIG_DIR` 等を引き継ぎ、
  sonnet 宛ての要求が LAN の LiteLLM に飛んで 400 になっていた。start.sh が claude-local worker に
  `SQUAD_WORKER_AGENT=claude-local` を渡し、verify-task.sh はそのときだけそれらの env を外す。
  `instructions/worker.md` には、claude-local worker は verifier サブエージェントを使わず
  `verify-task.sh` を使い、verdict が書けずに終わったら代替せず blocked で報告する、と書いた。
  検証先の env を自分で書き換えること (とくに外部サービスのモデルを使うこと) も禁止した (#69)。
- README の Prerequisites に PyYAML を追加した。`scripts/check_report_yaml.py` /
  `check_task_yaml.py` / `check_dashboard_update.py` と `squad graph` が使うのに、
  「標準ライブラリのみ」と書いていた (#65)。

- `notify-worker.sh` が Enter を打つ前に「テキストが本当に pane の入力欄へ乗ったか」を
  確認し、乗っていなければ `C-u` で消して再送するようにした (既定 5 回、待ち 3+6+9+12 秒。
  `SQUAD_SEND_RETRIES` で変更可)。乗らないまま終わった場合は Enter を打たず非 0 で返す。
  従来は TUI 起動中などに send-keys が黙って捨てられ、Dispatcher は発注したつもりなのに
  worker は待機し続ける取りこぼしが起きていた (Opencode W3 で再現)。
  - 照合プローブの抽出・比較は `LC_ALL=C` を明示する。UTF-8 ロケールでは `[!-~]` が
    照合順序で解釈され、環境によっては (この環境の `grep` は ugrep) ASCII 連続部分に
    一致しない。
  - pane 側は空白除去だけでは足りない。TUI が行頭に描く枠線 (`┃` 等) がパスの途中に
    残るため、ASCII 印字文字だけを残して比較する。

- `scripts/check_task_yaml.py` を追加。task YAML の必須フィールド・`agent`/`model` 値・
  `assigned_to` とファイル名の一致・`task_id` 重複・`acceptance_criteria`・`verify` (または
  `verify_skip_reason`)・`evidence_card` のプレースホルダ・`created_at` の ISO8601・
  `context.workspace` の存在を機械検証する。`--all` で `queue/projects/*/tasks/*.yaml` と
  `queue/projects/*/archive/*.yaml` を一括検査できる。task-yaml-author の下位モデル
  (Haiku / local-coder) 委譲判定に使う (SQUAD-260)。
- `scripts/check_dashboard_update.py` を新設。dashboard.md / dashboards/<project>.md
  の更新前後をイベント仕様 (JSON/YAML) と突き合わせて機械検査する。下位モデルへの
  dashboard-updater 委譲実験の前提として、既知の再発バグ（進行中タスクを「直近の
  完了タスク」欄に誤記載）を最優先で検出する。見出し・列名が見つからない場合は
  NG ではなく WARN とし、exit code は NG のみで 1 にする fail-soft 設計
  (SQUAD-259)。
- `check_dashboard_update.py` の履歴ファイル追記判定を「最終行が変わったか」から
  「行数が増え、かつ更新前の全行が順序を保って残っているか (先頭挿入でも検出可能)」
  に修正。実物の履歴ファイルはタイトル直後に最新行を先頭挿入する運用だったため、
  旧判定では見逃していた (SQUAD-262)。
- `dashboards/<project>.md` の Active タスク表に「状態」列を追加 (テンプレート・
  `dashboards/squad.md`・`instructions/dispatcher.md` を整合)。既存の
  `worktree`/`branch`/`開始日` 列は維持しつつ、進行中タスクの状況変化を行移動
  無しで反映できるようにした (SQUAD-262)。
- `dashboard.md` に残存していた重複「更新:」行 (末尾の旧 `## 更新` 見出し節) を除去。
  内容は既に `dashboards/squad_history.md` に記録済みのため情報欠落なし (SQUAD-262)。
- `scripts/measure_task_cost.py` に 5h/7d usage limit (quota) 消費の計測を追加した。
  `--quota-snapshot` で `/tmp/claude_usage_cache.json` (無ければ自 pane の
  `tmux capture-pane`) から現在の使用率 (%) を取得でき、report YAML の
  `quota_5h_before_pct` 等 (任意) に before/after を記録しておくと
  `quota_5h_delta_pct` / `quota_7d_delta_pct` / `quota_source` として出力される。
  この値はアカウント全体で共有されるため並行稼働する他 worker の消費と分離できない、
  という限界を明記した (SQUAD-265)。
- `start.sh -p` / `SQUAD_OWNED_PROJECTS` に `queue/projects/` 配下に無い project を
  指定した場合、警告してスキップするのをやめて `<project>/{tasks,reports}` を自動作成する
  ようにした。手動 `mkdir` 忘れで担当 0 件のまま watcher が idle 起動するのを防ぐ。
  併せて project 名に `/` と先頭ドットを禁止した (`queue/projects` の外を掘る typo 対策)。
- `start.sh` に `SQUAD_OWNED_PROJECTS` (カンマ区切り) を追加。指定した project の
  `.squad_session` マーカーを起動時に自動生成する。未指定の既定動作は変更なし。
  既に別 session を指すマーカーは無警告で奪わない (スキップ + 警告表示) (SQUAD-210)。
- `squad/watchd.py`: 担当 project が 0 件の起動を `warn_missing_markers()` で明示的に
  `[WARN]` ログするようにした (無言の空回りを可視化)。
- report YAML に必須フィールド `report_id` (UUIDv4) と任意の `git_head` を追加。
  `report_id` は report を新規作成するときに一度だけ発番し、修正・再出力・archive からの
  復帰では変えない。`queue/templates/report.yaml` / `instructions/worker.md` /
  `instructions/worker-codex.md` / `instructions/dispatcher.md` に発番ルールと Dispatcher
  側の重複判定手順を追記した (SQUAD-215/216)。
- report 通知に機械可読な識別子を付加:
  `[REPORT project=… worker=… task_id=… report_id=… content_sha256=… git_head=… attempt=N]`。
  Dispatcher は `(project, report_id)` の一致で重複を判定でき、`attempt` で再送かどうかが
  分かる (SQUAD-216)。
- `report_id` が無い / UUID でない / YAML を解釈できない report を握り潰さず、
  `[REPORT-INVALID]` として path・SHA-256・エラー内容付きで通知するようにした。UUID を
  後付けで推測することはしない (SQUAD-216)。
- 通知の永続キュー化 (`squad/notify_queue.py`, `squad notify pull/ack`)。watcher の通知を
  `queue/notifications/<session>/` へ priority (critical/normal/low) 付きで永続化し、
  Pane 0 へは未 ack が閾値を超えたときだけ 1 行サマリを出す (SQUAD-220)。段階導入のため
  既定は**従来どおり Pane 0 直送**で、`WATCH_NOTIFY_QUEUE=1` で opt-in する (flag を外せば
  従来動作へ即 rollback)。cross-review で出た blocking 3 件も併せて対応した (SQUAD-226):
  ① `events.json` が破損・読出し不能なときは「空 queue」と同一視せず、既存ファイルを保持
  したまま enqueue を失敗させて ledger の再試行に戻す。health の `queue_readable` を false
  にし、`[QUEUE-ERROR]` を Pane 0 へ直送する。`notify pull/ack` も 0 件表示ではなく exit 2
  で落とす。② critical だけでなく normal (既定 900s) / low (既定 3600s) も未 ack age で
  昇格させ、Dispatcher が pull を忘れても永久に沈黙しない。③ `instructions/dispatcher.md`
  に pull/ack 規約・具体コマンド・queue 異常時の報告手順を追記した。

### Fixed

- `squad/notify_queue.py`: `_load_strict()` が `path.exists()` の bool 判定に頼っていた
  ため、dangling symlink（リンク先が無い symlink）や ENOTDIR（親パスが非ディレクトリ）
  のケースで `exists()` が例外を出さず `False` を返し「空 queue」と誤判定されていた。
  未 ack 通知が読めないまま Dispatcher に何も伝わらず沈黙する不具合があった。
  `os.lstat()` で symlink 自体の存在を確認してから read する方式に変更し、「未作成」と
  「存在するが読めない」を区別、後者は `QueueUnreadableError` を送出するようにした
  (SQUAD-272, SQUAD-234 の続き)。
- `scripts/check_dashboard_update.py`: 正当な dashboard 更新を NG と誤検出する
  false positive を 2 件解消 (SQUAD-263 の A/B 実験で両レーンが同一の false
  positive を踏んだことから判明)。(1) `check_unrelated_changes` の許可範囲に
  dashboard.md の「アクティブ Project」表と「Active タスク」節本文
  (表が「（なし）」に置き換わる遷移も含む) を追加。(2) `find_active_task_table`
  の `worktree` 列必須条件を、見出しに「Active」を含むかどうかの判定に変更
  (squad 以外の project の Active タスク表は列構成が異なり worktree 列を
  持たないため、そもそも検出できていなかった)。本命の誤り検出 (進行中タスクを
  完了欄に誤記載) は修正後も exit 1 のまま維持されることをサボタージュ検証・
  実物 dashboard の使い捨てコピーで確認 (SQUAD-264)。
- `scripts/check_source_tree_clean.py`: `source_worktree` の allowlist 検証が
  `re.match` + `^...$` だったため、Python `re` の仕様上 `$` が文字列末尾の改行の
  直前にもマッチしてしまい、末尾に改行を1つ付けるだけでシェルメタ文字チェックを
  bypass できていた。`re.fullmatch` に変更して修正 (SQUAD-256, cross-review SQUAD-255)。
- `squad/watchd.py`: `WATCH_NOTIFY_QUEUE` を off に戻す (rollback) と、flag on 時に
  enqueue 済みの未 ack event が `_process_queue_fallbacks()` ごと呼ばれなくなり永久に
  Pane 0 へ届かなくなっていた不具合を修正。age-based fallback は flag の on/off に
  関わらず毎サイクル回すようにした。ただし `write_health()` の呼び出しは
  `notify_queue_enabled` が true、または既に notification ディレクトリが存在する場合
  だけに限定し、queue を一度も opt-in していない既定環境で `health.json` が新規作成
  され続ける副作用は避けた (SQUAD-228, cross-review SQUAD-229/230)。この判定・更新
  (`self.nq.dir.exists()` / `write_health()`) で `PermissionError` 等の I/O 例外が
  発生しても `cycle()` 全体を落とさないようにした。`run()` の主ループは `cycle()` の
  例外を捕捉しないため、ここで拾わないと watcher プロセスごと停止し、直前に実行済みの
  `_process_queue_fallbacks()` を含め以後の通知が恒久的に沈黙し得た
  (SQUAD-231/232, PR #31 re-review blocking)。ただしこの対応は `dir.exists()` /
  `write_health()` の経路だけを保護しており、それより手前で毎サイクル呼ばれる
  `_process_queue_fallbacks()` → `due_fallback()` は未保護のままだった。
- `squad/notify_queue.py`: `NotificationQueue._load_strict()` の `path.exists()` が
  try の外にあり、`queue/notifications/<session>/` 配下が権限で読めない
  (`os.chmod` mode 000 等) と `PermissionError` がそのまま `_process_queue_fallbacks()`
  経由で `cycle()` から伝播し、`run()` が捕捉しないため watcher プロセスごと恒久停止
  していた不具合を修正。`path.exists()` も read と同じ try に入れ、`OSError` 全般を
  `QueueUnreadableError` に正規化した。これにより既存の
  `except QueueUnreadableError` 経路 (`[QUEUE-ERROR]` を Pane 0 へ直送) が正しく効く
  ようになった。あわせて `_send_queue_alert()` の `mark_fallback_sent()` (backoff 状態の
  書込み) も同じ権限障害で失敗しうるため `OSError` を捕捉し、通知そのものは届いた上で
  次サイクルに再送する形にフォールバックするようにした
  (SQUAD-234, W4 re-review 実 filesystem 再現)。SQUAD-232 時点の回帰テストは mock 注入
  のみで実 filesystem の権限遮断を再現できておらず検出できていなかったため、
  `os.chmod` で実際に権限を落とす回帰テストを追加した。health.json 更新失敗の
  `[WARN]` ログは Dispatcher pane へは届かず、通常起動 (`start.sh`) では
  `/tmp/<session>-watch.log` に記録されるのみである点も実態に合わせて明記する。
- `squad/watchd.py`: 担当 project 0 件の警告が `print` のみで Dispatcher pane に
  届いていなかった不具合を修正。`warn_missing_markers()` に `notify_dispatcher()`
  呼び出しを追加した (SQUAD-212)。
- `squad/ledger.py`: `ReportLedger.baseline_seed()` を廃止した。ledger が存在しない
  ことを「新規導入」と「DB 消失・再作成」で区別できないまま delivered 登録していたため、
  DB 消失からの再作成時にまだ配達していない report まで永久に沈黙させる経路になっていた
  (SQUAD-218)。`Watcher.prepare_ledger()` からも呼び出しを削除し、`squad ledger seed`
  CLI サブコマンドも撤去した。導入直後は既存 report が一斉通知されるが、鳴らない経路を
  ゼロにする方針の下ではこれを受け入れる。
- `squad/ledger.py`: `delivery_key()` が返す invalid (`[REPORT-INVALID]`) 用キーに
  `path` を追加した。同一 project 内で report_id 欠落の別 worker が偶然同一内容の
  report を書くと、内容ハッシュだけをキーにしていたため一方だけが delivered となり、
  もう一方が永久に沈黙していた (SQUAD-218)。
- `squad/watchd.py`: `WATCH_NOTIFY_QUEUE` を on → off に戻す rollback で、既に enqueue
  済みの未 ack event の age-based fallback が `cycle()` の flag ガードで止まり、永久に
  Pane 0 へ届かなくなっていた不具合を修正 (PR #29 事後 cross-review, SQUAD-227/228)。
  `_process_queue_fallbacks()` を flag の on/off に関わらず毎サイクル実行するようにし、
  flag off 中も既存 queue の未 ack event が age 閾値超過で従来どおり Pane 0 へ届くように
  した。新規通知が flag off で queue を経由せず直送される既定挙動は変更していない。

### Changed

- report の配達判定を **mtime ベースから `(project, report_id)` ベースへ全面的に置換**
  (SQUAD-215 設計 / SQUAD-216 実装)。mtime は変更時刻であって到着時刻ではなく、mv/cp や
  archive からの復帰で過去の値を保てるため、同一性・順序の代理に使うと report を握り潰す。
  - `squad/ledger.py`: schema を `deliveries` (`(project, report_id)` 主キー、path、
    content_sha256、state、lease、attempt_count、next_attempt_at) へ移行。`claim/commit`
    を ID ベースに置換し、`release()` は再送予定を記録する `fail()` になった。
    `mtime_str` / `mtime_gt` / `seed_delivered()` は配達 API から削除
    (mtime 系は停止検知専用として `squad/watchd.py` へ移動)。
  - `squad/watchd.py`: 担当変更時の seed (`_seed_newly_owned()` / `_owned_initialized` /
    cutoff helper) と mtime による `stale` 分岐・「touch してください」WARN を**全廃**した。
    所有権の検出と report スナップショットを原子的に揃えることはできず、その隙間に書かれた
    report を永久に握り潰す TOCTOU になるため (PR #28 で 2 巡続けて blocking になった箇所)。
    処理済み report の再通知は共有 ledger が抑止し、ledger に無い report は 1 回だけ
    再通知される (永久沈黙より重複を選ぶ)。
  - 送信 / ledger 更新に失敗した report だけを 15秒 → 60秒 → 5分 → 30分 → 以降 30分ごとで
    再送する。**試行回数の上限は設けない** (有限上限は通信不能時に report を永久沈黙させる)。
    `next_attempt_at` / `attempt_count` は sqlite3 に永続化し、watcher 再起動後も維持する。
    DB を扱えない fail-open 時はプロセス内メモリで同じ backoff を適用する。
  - 旧 ledger (`reports` テーブル、または旧タブ区切りテキスト) は **delivered ID へ推測変換
    せず**空の配達表へ移行する。移行完了は log と Dispatcher 通知 (`[LEDGER] …`) で明示し、
    既存 report は最大 1 回だけ再通知される。旧テキストは `.legacy` へ退避する。
  - `squad/squad.py` の `ledger` サブコマンドを `claim/commit/fail` へ更新
    (claim は `<project> <report_id> <path> <sha>` を取る。`seed` は後日 baseline_seed
    廃止に伴い削除、詳細は Fixed 参照)。
- `watch.sh` (794行 bash) を `squad/watchd.py` + `squad/ledger.py` (stdlib only) へ
  全面移植し、`watch.sh` はそれを呼ぶ薄いラッパ (797→15行) に置き換えた (Issue #26)。
  report ledger は旧タブ区切りテキスト + `flock` から sqlite3 (`BEGIN IMMEDIATE`
  トランザクション) へ移行。旧 ledger からの移行は起動時に自動で行われる
  (`ReportLedger.migrate()`、詳細は README「ledger の実体は sqlite3」参照)。
  pidfile・起動コマンド・env (`SQUAD_SESSION` 等)・`discovery.yaml`・
  `.squad_session` マーカーによる運用互換は維持。旧 `tests/test_watch_report_ledger.sh`
  (66ケース) は `tests/test_ledger.py` (67 test) へ、`tests/test_watch_report_bridge.sh`
  相当の挙動確認は `tests/test_watchd.py` へ pytest として移植。`squad/squad.py` に
  `ledger` サブコマンドを追加 (Issue #26 の要求どおり、
  ledger の手動操作・デバッグ用。`watchd.py` 自体は `ReportLedger` をプロセス内で
  直接呼ぶため使わない)。

### Added

- ponytail 連携: `start.sh` が `PONYTAIL_DEFAULT_MODE` をロール別に設定 (Worker 1-3 は
  `full`、Dispatcher は `off`)。ponytail プラグイン導入済み環境では Worker が最小差分
  規範で実装するようになる。未導入環境では無視され従来通り。Worker 4 (Codex) は
  プラグイン機構がないため `instructions/worker-codex.md` に規範を直接記載し、
  cross-review の観点に過剰設計を追加。導入手順は README「Ponytail 連携 (任意)」参照。

### Fixed

- `watch.sh`: `.squad_session` マーカー未設定の project を起動時に1回だけ警告するように
  し、無言フォールバックによる通知漏れを可視化。また、マーカー追加等で project の担当
  セッションが切り替わった際、既存の完了済み report を既読扱いで初期化し、過去 report が
  一斉に再通知される問題を修正 (SQUAD-016)。
- `watch.sh`: 上記の既読化ロジックが、マーカー変更とほぼ同時に書かれた正当な新規 report
  や、担当が他セッションへ移り戻ってきた project の未通知 report まで握り潰してしまう
  cross-review 指摘 (PR #21) に対応。既読化カットオフをマーカーファイルの mtime ベース
  に変更し、このセッションが過去に一度でも担当した project は既読化そのものをスキップ
  するようにした。なお、マーカー編集直後に正当な report が書かれてから watcher がまだ
  それを処理していない状態でマーカーが再度編集されるという限定的な条件下では、既読化の
  取りこぼしが理論上残る (詳細は watch.sh 内のコメント参照)。
- `watch.sh`: marker (整数秒) と report (小数秒) の mtime 取得精度が揃っておらず、同一秒
  境界で新規 report を握り潰す不具合を修正 (PR #21 Codex cross-review F2)。report 側の
  mtime を整数秒に切り捨てて marker と同一精度で比較し、同一秒になった場合は既読化せず
  通知する側に倒した。

- `watch.sh`: report の通知済み状態を全 watcher 共有の永続 ledger
  (`queue/.report_ledger`) に移し、PR #21 Codex cross-review の F1 (major) / F3 (minor)
  を根本対応した (Issue #22)。1 report path につき 1 行 `<mtime>\t<path>` を持ち、
  判定と更新を `flock` で直列化する。これにより
  (a) 担当が A→B→A と移っても B が通知済みの report を A が再通知しない、
  (b) `.squad_session` の mtime を「担当切替時刻」の代理に使う必要が無くなった
  (`cp -p` / symlink 置換 / 時計ずれの影響を受けない)、
  (c) watcher 停止中に書かれた report を再起動後に拾える (従来は起動時 baseline で
  握り潰していた)。担当切替時の既読化ヒューリスティック
  (`REPORT_SEEN` / `EVER_OWNED` / marker mtime cutoff) は不要になったため削除。
  記録は `<mtime>\t<lease>\t<path>` の 3 列で、claim (配達権の取得) と
  commit (配達済みの確定) の 2 段階にしている。claim した時点で「通知済み」にすると、
  送信に失敗した report や送信前に watcher が死んだ report が二度と橋渡しされないため、
  claim は期限付きの lease として記録し、送信に成功して初めて配達済みへ確定する。
  送信に失敗したら claim 前の記録に戻す (行ごと削除すると、直前に配達済みだった古い版
  の記録まで失われ、更新前の mtime を掴んでいた別 watcher がその古い版を再通知できて
  しまう)。lease 期限が切れた記録は別の watcher が再び claim できるため、commit や
  ロールバック自体に失敗しても、watcher が再起動しても、project の担当が変わっても、
  通知が永久に失われることはない (期限は `WATCH_LEDGER_LEASE`、既定 60 秒)。ledger にアクセスできない異常時
  (lock file を開けない・書き込めない) も通知する側に倒す。claim は記録済み mtime より
  真に新しい場合のみ成立させ、更新前の mtime を掴んだ watcher が ledger を巻き戻して
  同じ版を二重通知することを防ぐ。
  commit / release は「自分が書いた claim がまだ残っているか」を claim token
  (claim 時に書いた lease 期限値) で照合してから更新する。mtime だけで照合すると、
  A の lease が切れた後に B が同じ mtime を再 claim した状況で、遅れて戻った A が
  B の claim を commit したり release で消したりできてしまう (PR #24 Codex review
  4th round B2)。また lease 期限切れであっても記録より古い mtime は claim させない
  (許すと ledger の mtime と呼び出し側の mtime が食い違い、commit が空振りして
  lease 切れ後に二重通知される。同 B1)。
  claim token は "<lease 期限>:<nonce>" 形式にする。期限値だけでは、新しい mtime の
  claim が既存 lease を待たずに成立する都合で、担当切替の瞬間に 2 つの watcher が
  同じ秒に同じ path を claim すると衝突しうる (PR #24 Claude review #1)。
  mtime は find %T@ の文字列を小数秒込みでそのまま記録・比較する。整数秒に切り捨てると
  同一秒内に書き直された report (in_progress -> blocked 等) が同じ版とみなされて恒久的に
  握り潰される (同 #2)。同一版かは文字列一致、新旧判定のみ数値比較で行う。
  mtime が記録より古い report は引き続き通知しないが (ledger 巻き戻し防止)、
  気づけない抑止にならないよう path ごとに 1 回 WARN をログに出す (同 #8)。
  なお次の 2 つは「握り潰して気づけない」より「重複通知」を選ぶ方針上の割り切りで、
  仕様として残している:
  (a) ledger 生成後に queue/projects へ現れた project (archive からの復元など) の
      既存 report は、ledger に記録が無いため通知される。
  (b) ledger ファイルを削除して作り直すと、その時点で queue にある report は
      すべて通知済みとして再登録される (停止中セッションの未配達 report を含む)。
  6 巡目レビュー (Claude multi-agent) 対応: (i) ledger の書き換えを「既存 ledger を
  読めなければ何も変更しない」helper (`_ledger_rewrite`) に集約した。従来はグループ
  コマンドの終了ステータスが最後の printf に化けるため、ledger を読めない状態で
  claim すると ledger 全体が新規 1 行に置き換わり、全 report の配達済み記録が消えて
  一斉再通知になった (6th #1)。(ii) 新旧判定の `gt` を整数部・小数部分離の比較にした
  (awk の double は約 16 桁で、find %T@ の 20 桁では下位桁が落ちて新しい版を STALE と
  誤判定する。6th #8)。(iii) 中間リビジョンだけが書いていた旧 2 列形式の互換読みを
  削除した (整数秒 mtime のため実際には互換にならず、全件再通知や誤 STALE を招く。
  6th #3。pre-merge リビジョンの watcher を動かしていた場合は ledger を削除して
  作り直すこと)。(iv) discovery / sweep / stall 通報も送信失敗を握り潰さないようにした
  (nudge は PENDING_NUDGE として毎サイクル再送、stall は通報済みマークを送信成功時のみ
  更新。6th #2)。(v) baseline seed の失敗を全経路で WARN ログするようにした (6th #4)。
  (vi) claim が fail-open して ledger に記録が無い場合のログを実態に合わせた (6th #5)。
  (vii) mtime 巻き戻しの WARN は同じ path・同じ mtime が 2 サイクル連続したときだけ
  出す (担当切替時の良性競合で 1 回限りの WARN が消費されるのを防ぐ。6th #6)。
  7 巡目レビュー (Codex) 対応: claim は ledger への記録に成功したときだけ token を返す
  (記録できていない token を返すとログと再送時期が実態と食い違う)、seed の find|awk
  失敗を PIPESTATUS で検査して部分 ledger を正本にしない、保留 nudge がある間は
  discovery を延期して 1 スロットの PENDING_NUDGE を上書きしない、STALE の連続判定を
  サイクル単位の集合入れ替えにして「過去に一度見た」だけで WARN を消費しないようにした。
  ledger ファイルが存在しない場合のみ、監視開始前に `queue/projects` 配下の既存 report を
  すべて通知済みとして一括登録する (担当 project だけを登録すると、後から起動した別
  セッションの watcher が自分の担当 project の過去 report を一斉通知してしまうため)。
  `queue/` は .gitignore 済みで、ledger は commit されない。
  8 巡目レビュー (Codex) 対応: `flock` (util-linux) を必須化した (無ければ起動時に
  エラー終了。ロック無しフォールバックは複数 watcher の read-modify-rename が交錯し、
  配達済み行の消失や二重通知を招くため削除)。ledger の path 照合を awk の `-v` から
  環境変数 (`ENVIRON`) 渡しに変更した (`-v` は値の backslash エスケープをデコードする
  ため、リテラル `\n` 等を含む path で照合が恒久的に外れて毎回再通知される)。タブ・
  改行を含む path はタブ区切り行指向の ledger 形式と両立しないため記録せず、claim
  未記録の WARN 付きで通知する (fail-open)。

### Added

- `dashboard-updater` サブエージェントを追加し、dashboard 更新の定型作業を
  Dispatcher から委譲可能にした。
- GitHub Actions による CI を追加 (Issue #23)。`bash -n` による構文チェック、
  `tests/*.sh` の実行、`git diff --check`、`shellcheck --severity=warning` を push / PR で
  自動実行する。
- `tests/test_watch_report_ledger.sh`: ledger の claim semantics (再通知しない / mtime
  更新で再通知 / 別プロセスの通知済み状態を尊重 / 並行 claim の直列化 / 1 path 1 行) を
  watch.sh 本体から関数を source して検証する。旧 `tests/test_watch_mtime_boundaries.sh`
  は対象の `should_suppress()` が削除されたため置き換え。
- `tests/test_watch_report_bridge.sh`: report-bridge ループ (claim → 送信 → commit /
  ロールバック) の結合テスト。tmux をスタブに差し替えて watch.sh を実プロセスとして
  起動し、送信失敗時に配達済みにしないこと・復旧後に再送すること・二重送信しないことを
  検証する。watcher 2 プロセス + `.squad_session` 切替のシナリオも含み、担当が移っても
  配達済み report を再通知しないこと・新規 report を新担当だけが 1 回通知することを
  ループレベルで検証する (Issue #22 F1)。

### Changed

- Dispatcher pane (Pane 0) の起動モデルを `SQUAD_DISPATCHER_MODEL` 環境変数（デフォルト
  `sonnet`）で指定できるようにし、Dispatcher の token 消費を削減。
- worker report 様式をスリム化: `summary` は 10 行以内、`details` ブロックを廃止し
  必要な場合のみ `details_path` で詳細ファイルを参照する方式に変更
  (`instructions/worker.md`, `instructions/worker-codex.md`, `queue/templates/report.yaml`)。
- Dispatcher のセッション開始時復元を軽量化: `dashboards/<pj>.md` はアクティブタスクが
  ある PJ のみ読み、`search_memory` の `limit` を 30→10 に削減 (`instructions/dispatcher.md`)。
- Dispatcher 起動モデルのデフォルトを sonnet から opus に変更（曖昧指示の明確化を優先する
  ユーザー判断）。
- squad 運用のトークン消費監査 (ORCH-005) の上位提案5件を実装 (ORCH-006):
  `dashboard.md`/`dashboards/<pj>.md` の「更新:」行を直近1件のみ保持し過去履歴を
  `*_history.md` にローテーションする運用を明文化・`dashboard-updater` サブエージェントに
  実装、worker 側の report 保存後の手動 send-keys 通知を廃止して `watch.sh` 自動通知に一本化、
  `report.yaml` の `summary` 10行厳守と超過時の `details_path` 必須化を強化、
  Plan/設計文書の cross-review 提出前 author セルフチェックリスト（時間上限・優先順位・
  計時源・境界演算子統一 + advisor 確認）を追加。
- `task-yaml-author.md` の worktree セットアップ (Step 0) テンプレートに
  codegraph index 構築手順を追記し、以後発行されるタスクの worktree で
  `.codegraph/` が未初期化なら `codegraph init -i` で自動的に init、既存 worktree
  再利用時は `codegraph sync` で index を更新するようにした（CLI が無い/失敗する
  環境では fail-soft でスキップ）。
- Dispatcher 指示書を Opus 5 前提にチューニング (`instructions/dispatcher.md`):
  「報告スタイル」節を新設して冗長化・過剰な実況・不要な訂正narrationを抑制、
  サブエージェントを `task-yaml-author` / `dashboard-updater` の 2 つに限定、
  冒頭に「スコープの原則」を追加してタスクの勝手な膨張を抑止、`/compact` を
  「5 タスクごと」から「残量 20% 未満」に変更（1M context で長期一貫性が保たれるため
  予防 compact はむしろ状態を失う）、worker のモデル選択基準を「難しさ」から
  「規模（触るファイル数・横断範囲）」に変更し複数ファイル横断の実装は opus を
  指定するようにした。`task-yaml-author` にも同じ `model:` 選択基準を追記。
  あわせて cross-review (PR #18) 指摘対応として、`task-yaml-author` の返却サマリに
  `model:` 行を必須化し（Dispatcher は生成 YAML を読まないため、書かないと
  `notify-worker.sh --model` に渡す値が伝わらず YAML の宣言と実モデルがズレる）、
  「スコープの原則」に watcher 由来の自動発見候補は対象外である旨を明記した
  （Discovery / Triage の起票ループを止めないため）。

### Fixed

- fresh clone 実走テスト (SQUAD-011) で見つかった onboarding friction を修正
  (SQUAD-012): Prerequisites に `gh`/`git` を明記、`context/project.md` の
  単一テンプレート運用を README/`instructions/worker.md` に整合、`start.sh` に
  `SQUAD_ENABLE_CODEX`（既定 1）を追加し Pane 6/Codex 起動をスキップ可能に、
  README のコンポーネント表に `task-yaml-author.md`/`verifier.md` と
  `{WORK_DIR}` の定義を追加、`workspace_path` の説明追記と usage 例の非ROS化、
  `watch.sh` の自動/手動起動・停止の説明を一箇所に整理。
- `instructions/worker-codex.md` の kioku-mesh 節が「必読」と書かれ、他の指示書
  (`instructions/worker.md` 等) と異なり未設定環境でのスキップ条件が書かれていなかった
  不整合を修正。設定が無ければスキップしてよい旨を明記。
- `context/project.md` テンプレートに残っていた ROS2/Jazzy 固有の既定値を、squad が
  技術スタック非依存であることに合わせて汎用プレースホルダに置き換え。
- start.sh 内の instructions/*.md プレースホルダ展開 (`{SQUAD_ROOT}` / `{N}`) を
  sed から `scripts/render_prompt.py` (python3 str.replace) に置き換え。クローン先
  パスに `&` `|` `"` 等の特殊文字が含まれても正しく展開されるようになった
  (PR #6 re-review 対応)。
- start.sh が tmux pane に送る send-keys コマンド行自体に埋め込まれる `$SCRIPT_DIR` /
  `$WORKSPACE` / settings ファイルパスも `printf '%q'` でエスケープするよう修正。
  従来は render_prompt.py への引数のみ保護されており、`cd $SCRIPT_DIR` や
  `--add-dir "$WORKSPACE"` 等のコマンド行自体は raw のままだったため、クローン先
  パスに `&` `|` `"` `;` を含むと pane 側シェルが起動コマンドを誤ってパース・分解して
  しまう不具合があった (PR #6 cross-review F2 対応)。
- `watch.sh`: worker が一度停止通報された後に活動再開したことを検知したら
  `STALL_NOTIFIED` をリセットし、同一タスク内で再び停止した際にも再通報できる
  ようにした。従来は task YAML の mtime をキーに「同一タスクにつき生涯 1 回だけ」
  通報する設計だったため、一度復旧した worker が再度停止しても Dispatcher が
  気づけなかった (SQUAD-013)。再通報の解禁には活動再開が
  `WATCH_STALL_RESUME_CYCLES`（既定 2 = 30s）連続したことを条件とし、1 サイクル
  だけの揺れでは解禁されないスパム防止ガードを入れた。あわせて、再開カウント
  (`RESUME_COUNT`) がタスク完了時にリセットされず次タスクへ持ち越されてしまい、
  タスク跨ぎで 1 サイクルの揺れだけで誤って再通報が解禁される不具合を修正
  (PR #12 cross-review 対応)。
