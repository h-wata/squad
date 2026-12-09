# ハーネス構成の比較ベンチマーク

ハーネスの変更 (探索グラフ、Trace 検索、kioku-mesh 連携など) が性能に効いたと主張する前に、
この手順で構成どうしを比べる。ADR 0005 で Issue #34 を 3 構成で手作業で比べた手順を一般化したもの。
task を自動で投げる runner は持たない (構成を切り替えるたびに環境を作り直すので、手順書で足りる)。

## 用語

- **suite**: 比べる題材。1 つ以上の Issue と、作業を始める main の commit の組 (例: `issue34`)
- **config**: ハーネス構成のラベル (例: `claude-sonnet` / `claude-qwen` / `opencode-qwen`、
  `baseline` / `graph` / `trace` / `context-compiler`)
- **trial**: 同じ suite × config を流した回数の番号 (1 始まり)

## 手順

1. **suite を決める。** 題材の Issue と、作業を始める commit (`git rev-parse origin/main`) を控える。
   全 config・全 trial でこの commit から worktree を作る。
2. **config を決める。** 比べたい構成に加えて、Qwen3.8-Flash-Next で動く構成
   (`SQUAD_W<N>_AGENT=claude-local`) を必ず 1 つ入れる。1 つの config は 3 trial 以上流す。
3. **task YAML を書く。** config・trial ごとに 1 つ書く。差分は `assigned_to` / `agent` / `model` /
   `context.workspace` / `task_id` / `bench` だけにする。`task_id` は trial ごとに変える
   (例: `BENCH-issue34-sonnet-1`)。`task_id` は trial ごとの実行 ID を兼ねるので、同じ値を使い回さない。`bench` は次の形で、`check_task_yaml.py` が形式を検査する。

   ```yaml
   bench: {suite: "issue34", config: "claude-sonnet", trial: 1}
   ```

4. **流す。** 普段どおり Dispatcher から振る。worker は report に `session_id` を書く
   (同じ cwd の並行セッションを混ぜずに token を測れる)。やり直しが起きたら、上書きされる前の
   report を `reports/archive/` に移しておく (重複作業率は report の件数から数える)。
5. **再起動後の復元を見る trial を決める (任意)。** 途中で Dispatcher に `/clear` を入れ、
   `squad graph status` が未完了の task を全件出せたかを手で判定し、その trial の report の `notes` に
   `restore: ok` か `restore: ng (<出なかった task_id>)` と書く。集計は自動化しない。
6. **計測する。** 各 task の report を受け取ったら、その都度実行する。

   ```bash
   python3 scripts/measure_task_cost.py --project <pj> --task-id <task_id>
   ```

   `bench` は `metrics/task_costs.jsonl` のレコードにそのまま書き写される。
7. **集計する。**

   ```bash
   squad graph sync
   python3 scripts/bench_report.py
   ```

## 結果を読む前の実行確認

数字を比べる前に、次の 3 つを確認する。どれかが崩れていれば、その config の数字は使わない。

1. **実行件数**: 各 config の `trials` が想定どおり (3 以上) か。足りなければ流し忘れか、計測 (`measure_task_cost.py`) の漏れ
2. **出力の存在**: 各 trial に report (`reports/` か `reports/archive/`) と `metrics/task_costs.jsonl` の行があるか。
   成功の trial では、受け入れ条件の成果物 (PR・commit・ファイル) が実際にあるか。速い trial ほど、作業が
   行われずに終わっていないかを疑う
3. **失敗の数**: `成功` が `trials` より少ない config は、失敗した trial の token と時間が中央値に混ざる。
   失敗の原因 (エラー・タイムアウト) を report で確認してから数字を読む

## 差の判定ルール

2 つの config の差は、**中央値の差が、2 つの config の最小〜最大の幅のうち広い方より小さければ「差なし」** と読む。
中央値の差が広い方の幅に収まっているなら、同じ構成を測り直しても同じくらいずれる。

- 例: A の wall_clock_sec が中央値 120、最小〜最大が 90〜160。B が中央値 110 で幅が 100〜120 (20) なら、広い方は A の 70。差 10 は 70 より小さいので差なし
- 幅は失敗した trial も含めた全 trial から計算する。失敗で極端に短く (長く) なった trial が幅を広げ、「差なし」に
  寄りやすくなる。`成功` が `trials` より少ない config は、原因を確認してから判定する
- trial が 3 件程度だと、外れ値 1 件で幅が大きく広がる。幅は粗い目安として読む
- 幅が `-` (trial 1 件) の config は判定できない。trial を足す
- 「差あり」と書くときは、数字と一緒に trial 数・最小〜最大・何が効いたか (限界要因) も書く。限界要因を
  説明できない差は「結論なし」にする
- `bench_report.py` は 1 行ずつ出すだけで、2 行を比べた「差なし」の表示はしない (config の組み合わせが
  多く、どれを基準にするかは読む人が決めるため)。上の規則で手で判定する

出典: ばらつきと実行確認の考え方は pstack (MIT) の principle-explain-the-number と benchmark-checklist を参考に、
squad の用語で書き直した (文章の丸写しではない)。
<https://github.com/michael-denyer/pstack-claude/tree/46aeee2de99972fe3ca6b977f9804c648e40d2e3/plugins/pstack/skills>

## 出力の読み方

`bench_report.py` は suite × config ごとに 1 行を出す。数値は trial の中央値で、測れなかった値 (unknown) は除く。末尾の 2 列は、中央値だけでは分からない
ばらつきを「最小〜最大」で出す。

| 列 | 意味 |
|---|---|
| trials | 集計した trial 数。同じ task を測り直したときは最後の計測だけを使う |
| 成功 | `status: completed` かつ `verify_status: pass` の trial 数 / trials |
| input_tokens ... cache_creation_tokens | token の中央値 |
| wall_clock_sec | task YAML の発行から report の `completed_at` までの秒数の中央値 |
| attempts | verify の試行回数の中央値 (verdict が無ければ `-`) |
| wall_clock_sec 最小〜最大 | wall_clock_sec の最小〜最大。測れなかった trial は除く。有効な trial が 1 件以下なら `-` |
| tokens合計 最小〜最大 | trial ごとの token 合計 (input / output / cache_read / cache_creation のうち測れたものの和) の最小〜最大。1 つも測れていない trial は除く。有効な trial が 1 件以下なら `-` |
| 重複作業 | 同じ task に report (cross-review を除く) が 2 件以上ある trial 数 / trials。索引が無ければ `-` |

数字を読むときの注意:

- trial が 3 回程度だと差は誤差に埋もれやすい。成功の数と、受け入れ条件の矛盾を報告したかどうか
  (ADR 0005 の表) のような質的な差も一緒に見る
- `attribution: approximate` のレコードは、同じ cwd の並行セッションの token を含みうる
  (`notes` に出る)。比べる trial はなるべく並行させない
- 5h/7d の quota はアカウント全体で共有されるので、構成の比較には使わない
- `metrics/task_evals.jsonl` (`scripts/eval_trajectory.py`) の `verify_attempt` / `verify_result` は、watchd が
  attempt ごとに写した `queue/projects/<pj>/verdicts/` から読む。写し始める前 (SQUAD-397 より前) の task は null。
  再試行で pass した trial は `verify_attempt >= 2` かつ `verify_result: pass`

## 実行過程の指標を週 1 回まとめて評価する

`scripts/eval_trajectory.py --backfill` は、各 project の `reports/archive/` にある最終 report
(`status` が completed / blocked) のうち、`metrics/task_evals.jsonl` にその `report_id` の error の無い行が
まだ無いものだけを評価して追記する。review の YAML と途中の report は対象外。再実行しても評価済みの `report_id` は
増えない。transcript が見つからない report は行を書かず stderr に出す。それ以外の理由で評価できなかった report は
`error` 付きの行で残り、`bench_report.py` の集計には入らず、次回の実行でやり直す。

transcript (`~/.claude/projects/`) は 30 日で消える。消えた後は評価できないので、それより短い間隔 (週 1 回) で回す。
副 worktree から実行しても、worker の transcript は主 checkout の `config/claude-worker/` の下を探す。

```bash
# 手動
python3 scripts/eval_trajectory.py --backfill

# cron (毎週月曜 09:00)
0 9 * * 1 cd /home/gisen/work/squad && python3 scripts/eval_trajectory.py --backfill >> /tmp/eval_backfill.log 2>&1
```

## レビューの指示が回帰を拾えるかを測る

agent や skill の指示が実際に効いているかは、`scripts/eval_review.py` で測る (#159)。決まりを足したり要約したり
する前後で流し、拾えた数が下がっていないことを確かめる。

```bash
python3 scripts/eval_review.py --instructions .claude/agents/code-quality-reviewer.md --delivery system \
    --source ~/work/kioku-mesh --repeat 2 --out /tmp/eval-cqr
```

- case は `tests/fixtures/review_eval/cases.json`。回帰を含む patch と、含まない対照の patch がある。
  case を足すときは、patch、Issue の本文、回帰の指摘に当たる `finding_regex` (1 行の中で全部当たる) を書く。
- `--delivery` は指示の渡し方。`system` は subagent の定義の本文と同じ位置、`user` はユーザーの発言、
  `skill` は `/<name>` で呼ばせる形。#157 では `system` が 0/10、`user` が 3/10 だった。
- 対照の case で当たった行は表示されるが、「問題ない」と書いた行にも当たる。誤った指摘かは読んで確かめる。
- 1 通りあたり 10 本でも、3/10 と 0/10 は偶然を否定できない。差の読み方は上の「差の判定ルール」に従う。
- レビュアーは、手元の Claude Code の設定 (`~/.claude` の CLAUDE.md や plugin) を読み込む。比べる 2 通りは
  同じ設定で流す。

## watchd のテストがバグを捕まえるかを測る (mutation テスト)

`squad/watchd.py` をわざと少しずつ壊した版 (変異) を作り、watchd のテストが落ちるかを mutmut で見る (#161)。
重いので CI には入れず、watchd のテストを大きく変えたときに手で流す。

```bash
PYTHONPATH= uv run --with mutmut --with pyyaml --with pytest mutmut run --max-children 2
PYTHONPATH= uv run --with mutmut --with pyyaml --with pytest mutmut results   # 生き残った変異の一覧
PYTHONPATH= uv run --with mutmut --with pyyaml --with pytest mutmut show <変異の名前>
```

- 設定は `pyproject.toml` の `[tool.mutmut]`。作業用のコピーは `mutants/` に作られる (git 管理外)。
- `PYTHONPATH=` で空にするのは、ROS などの `PYTHONPATH` が pytest の plugin を読み込み、テストの収集が壊れるため。
- テストは `import watchd` で読み込むが、mutmut は変異を `squad.watchd` という名前で記録する。そのため
  `tests/conftest.py` が、mutmut の下でだけ名前を揃えている。
- 2 並列で全体を流すと約 35 分かかる。関数を絞るときは `mutmut run "squad.watchd.xǁWatcherǁcheck_workers*"` のように名前を渡す。
- テストを変えた後に古い結果が使われるときは、`mutants/mutmut-stats.json` を消してから流し直す。
