# Issue: bug: local_index の検索・rebuild・トランザクションの不具合 (7 件)

同じモジュールの不具合を 7 件まとめた。直したら下のチェックを付ける。

- [ ] A-B06
- [ ] A-B07
- [ ] A-B13
- [ ] A-B14
- [ ] A-B15
- [ ] A-B18
- [ ] A-B19

## A-B06 rebuild に型の不正な obs が 1 件混じると、rebuild 全体がロールバックして失敗する

重大度: Medium

- 現象: `Observation.from_json` は型を検証しない。`subject` が list の obs を `rebuild_from_raw_records` に渡すと、`executemany` のバインドで `ProgrammingError` が出て全体が失敗する。単発の upsert は成功するので、非対称になる。
- 再現手順: 正常 obs と `{"subject": ["a"], ...}` の obs を `rebuild_from_raw_records(iter([good, bad]), iter([]))` に渡す。
- 期待: 不正な行だけ飛ばし、正常な行は索引に入る。
- 実際:
  ```
  _rebuild_from_observations transaction failed: Error binding parameter 6: type 'list' is not supported
  rebuild raised ProgrammingError ...
  good indexed: False
  single upsert of good ok: True
  ```
- 該当箇所: src/kioku_mesh/memory/local_index.py:1752 (executemany), :1813-1819, :1989-1990 (`_apply_repair` も同じ経路)。関連: issue 106 (型ドリフトの方針)。

## A-B07 `LocalIndex.upsert` が `TypeError` で落ちると rollback されず、共有接続に未コミットの transaction が残る

重大度: Medium

- 現象: `tags: 5` の payload で `' '.join(obs.tags)` が `TypeError` を出す。`except sqlite3.Error` にしか rollback が無い。
- 再現手順: `Observation.from_json('{"content":"x","tags":5,...}')` を upsert し、`idx._conn.in_transaction` を見る。
- 期待: 例外時に rollback され、半端な INSERT は残らない。
- 実際: `E2 raised TypeError can only join an iterable` / `in_transaction: True` / `find: True`。次の無関係な commit で半端な状態が確定する。subscriber 経由で peer の payload から起こせる。
- 該当箇所: src/kioku_mesh/memory/local_index.py:~992-1050 (upsert), ~1037 (join)。関連: issue 106。
- 裏付け (`r_b7.py`、使い捨て worktree /tmp/km-audit-a2 で再実行):
  ```
  raised TypeError can only join an iterable
  in_transaction: True  row visible on same conn: True
  ```

## A-B13 3 文字未満の検索語が `payload_json` 全体への LIKE になり、JSON のキー名やホスト名に当たる

重大度: Medium

- 現象: 短い語は `LOWER(payload_json) LIKE '%term%'`。本文と無関係なキー名 (`pc_id`, `client_id`)、client_id 内のホスト名、UUID、時刻に当たる。
- 再現: 本文 `nothing relevant here` の 1 件で `query='id'`, `'pc'`, `'zz'` を検索する。
- 期待: FTS の対象列 (content/subject/summary/tags/project) と同じ範囲で照合し、0 件。
- 実際: `id 1 / pc 1 / zz 1 / qq 0`。`zz` はホスト名 `hwatahome-jazzy` に当たった。
- 該当箇所: src/kioku_mesh/memory/local_index.py:308-309, :572, :617, :689

## A-B14 LIKE 経路で大文字小文字の正規化が噛み合わず、非 ASCII の短い語が当たらない

重大度: Medium

- 現象: 語は Python の `lower()`、列は SQLite の `LOWER()` (ASCII のみ) で正規化される。FTS 無効時はすべての語がこの経路を通る。
- 再現: 本文 `Ünï ÄÖ text` に対して `query='Ä'` と `query='ä'` で検索する。
- 期待: 1 件。実際: `query='Ä': 0  query='ä': 0` (`text` は 1)。
- 該当箇所: src/kioku_mesh/memory/local_index.py:573, :617, :679, :690

## A-B15 cursor と FTS 語を併用すると SQL が `ambiguous column name` になり、毎回黙って LIKE に落ちる

重大度: Medium

- 現象: cursor 句 `observation_id < ?` が修飾されておらず、FTS の JOIN と衝突する。例外は debug ログに出るだけ。
- 再現: `search(query='hello', until_iso='9999', cursor_observation_id='zzzz')` を DEBUG ログ付きで実行する。
- 実際: `DEBUG LocalIndex.search FTS failed, falling back to LIKE: ambiguous column name: observation_id`
- 期待: `o.observation_id < ?` と修飾され、FTS 経路で返る。
- 該当箇所: src/kioku_mesh/memory/local_index.py:491, :585-595

## A-B18 `include_deleted=True` でも、FTS 語 (3 文字以上) では削除済みの行がヒットしない

重大度: Low-Medium

- 再現: 削除済みの obs に対して `query='hello', include_deleted=True` は 0 件、語なしは 1 件、`query='he'` は 1 件。
- 期待: 語の長さによらず削除済みの行も返す。
- 該当箇所: src/kioku_mesh/memory/local_index.py:1074-1075 (mark_deleted が FTS 行を消す), :903 (rebuild_fts は live のみ)

## A-B19 `limit<=0` の扱いが `and` と `and_or` で食い違う

重大度: Low

- 再現: `limit=0` / `-1` で、`and` は 1 件、`and_or` は 0 件。
- 期待: 同じ結果 (または ValueError)。
- 該当箇所: src/kioku_mesh/memory/local_index.py:596, :606, :729, :1112-1117。呼び出し側での検証有無は未確認 (担当外)。

---
対象: main 8e158b6。自動監査 (Squad KM-498/499) で見つけ、再現スクリプトで確かめた。
