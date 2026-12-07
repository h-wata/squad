#!/bin/bash
# Tmux マルチエージェントシステム起動スクリプト
# Claude (W1-W3) + Codex (W4) 対応

set -e

usage() {
    echo "使用方法: $0 [-s session_name] [-p project1,project2] <workspace_path>"
    echo "例: $0 -s rmf -p rmf_ws ~/rmf_ws/src"
    echo "  -s: tmux セッション名 (優先順: -s > SQUAD_SESSION env > 対話入力 > ros-agents)"
    echo "  -p: このセッションが担当する project (SQUAD_OWNED_PROJECTS env と同義)"
    exit 1
}

while getopts "s:p:h" _opt; do
    case "$_opt" in
        s) SQUAD_SESSION="$OPTARG" ;;
        p) SQUAD_OWNED_PROJECTS="$OPTARG" ;;
        *) usage ;;
    esac
done
shift $((OPTIND - 1))

# 引数チェック
if [ $# -lt 1 ]; then
    usage
fi

WORKSPACE="$(cd "$1" 2>/dev/null && pwd)" || {
    echo "エラー: ワークスペース '$1' が見つかりません"
    exit 1
}

# セッション名が -s でも env でも指定されていなければ、対話端末なら聞く
# (非対話 [CI 等] は従来通り既定値 ros-agents に落とす)
if [ -z "${SQUAD_SESSION:-}" ] && [ -t 0 ]; then
    read -rp "tmux セッション名 [ros-agents]: " SQUAD_SESSION
fi
SESSION_NAME="${SQUAD_SESSION:-ros-agents}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# SQUAD_ENABLE_CODEX=0 で w4 window (Worker 4 / Codex) の起動を丸ごとスキップできる
# (codex CLI を使わない環境向け)。既定は 1 (従来通り Codex を起動)。
ENABLE_CODEX="${SQUAD_ENABLE_CODEX:-1}"
# SQUAD_ENABLE_OPENCODE=1 で term window に Opencode を起動できる。既定は 0 (汎用ターミナル)。
# narrow pane で opentui キャンバス描画が SIGILL クラッシュする不具合があり、
# 常用の必要性も薄いため既定オフに変更。
ENABLE_OPENCODE="${SQUAD_ENABLE_OPENCODE:-0}"
# Opencode の既定モデル。常用は Flash-Next (LAN vLLM 上の local/qwen38-flash-next)。
# 切り替えの根拠は ADR 0004。
OPENCODE_MODEL="local/qwen38-flash-next"
OPENCODE_MODEL_Q="$(printf '%q' "$OPENCODE_MODEL")"
# SQUAD_W1_AGENT / SQUAD_W2_AGENT / SQUAD_W3_AGENT で worker ごとに claude か opencode を
# 選ぶ。既定は claude。判断 (Dispatcher=Opus) と最終レビュー (Codex W4) は Claude 系に
# 残したまま、実装 worker だけをローカル LLM に倒せるようにするための口。
# 全台を opencode にすると死角が揃うので、検証は必ず別系統のモデルで行うこと
# (scripts/verify-task.sh の既定は sonnet)。
# 取りうる値:
#   claude       … Claude Code + Claude モデル (従来)
#   opencode     … Opencode + ローカル LLM
#   claude-local … Claude Code + ローカル LLM。サブエージェント / hook / Skill が
#                  そのまま効くうえ課金 0。実測ではこれが最も成果が良かった
#                  (三つ巴比較: 301 tests、受け入れ条件の矛盾を自分から報告)。
#                  ただし Anthropic 公式は非 Claude モデルへの routing を
#                  サポートしないので、更新で壊れうる前提で使うこと。
LOCAL_BASE_URL="${SQUAD_LOCAL_BASE_URL:-http://dell-server01.cs.local:4000}"
LOCAL_MODEL="${SQUAD_LOCAL_MODEL:-qwen38-flash-next}"
LOCAL_AUTH_TOKEN="${SQUAD_LOCAL_AUTH_TOKEN:-sk-local-dummy}"
LOCAL_CONTEXT_TOKENS="${SQUAD_LOCAL_CONTEXT_TOKENS:-262144}"
WORKER_AGENTS=('' claude claude claude)   # index 1-3 を使う (0 は捨て)
ANY_OPENCODE=0
ANY_CLAUDE_LOCAL=0
for n in 1 2 3; do
    _var="SQUAD_W${n}_AGENT"
    _val="${!_var:-claude}"
    case "$_val" in
        claude) ;;
        opencode) ANY_OPENCODE=1 ;;
        claude-local) ANY_CLAUDE_LOCAL=1 ;;
        *)
            echo "$_var は claude / opencode / claude-local のいずれかを指定してください (指定値: $_val)" >&2
            exit 1
            ;;
    esac
    WORKER_AGENTS[n]="$_val"
done
# claude-local worker 用の CLAUDE_CONFIG_DIR。~/.claude/settings.json の
# permissions.ask (Bash(git commit*) / Bash(rm *) 等) は project 側 allow でも
# bypassPermissions でも突破できず、tmux 越しの worker を無言で止める。
# user 設定の出所ごと差し替えて、手元の対話設定に触れずに ask を外す。
# 詳細は config/claude-worker/README.md。
WORKER_CONFIG_DIR="$SCRIPT_DIR/config/claude-worker"
# claude worker も同じ CLAUDE_CONFIG_DIR で ask を外す。CLAUDE_CONFIG_DIR を変えると
# ~/.claude の OAuth 認証も見えなくなるので、`claude setup-token` で発行した長期トークンを
# このファイルに置いたときだけ有効にする (トークン本体は pane のコマンド行に出さず $(cat) で読む)。
CLAUDE_TOKEN_FILE="${SQUAD_CLAUDE_TOKEN_FILE:-$HOME/.config/squad/claude-oauth-token}"
CLAUDE_WORKER_NO_ASK=0
# 読めない・空白だけのファイルだと空トークンで起動してログイン待ちのまま止まるので、有効にしない。
if [ -r "$CLAUDE_TOKEN_FILE" ] && grep -q '[^[:space:]]' "$CLAUDE_TOKEN_FILE"; then
    CLAUDE_WORKER_NO_ASK=1
fi
if [ "$ANY_CLAUDE_LOCAL" = "1" ] || [ "$CLAUDE_WORKER_NO_ASK" = "1" ]; then
    if [ ! -f "$WORKER_CONFIG_DIR/settings.base.json" ]; then
        echo "エラー: $WORKER_CONFIG_DIR/settings.base.json がありません (claude-local worker と $CLAUDE_TOKEN_FILE を置いたときに必須)" >&2
        exit 1
    fi
    # worker ごとに <session>/w<n> を CLAUDE_CONFIG_DIR にする。Claude Code は /model などで
    # その中の settings.json を書き換えるので、共有すると 1 人の切り替えが他の worker と
    # repo の追跡ファイルに波及する。settings.json は起動のたびにひな形から作り直す。
    # 新しい CLAUDE_CONFIG_DIR は初回オンボーディング (テーマ選択 / セキュリティ注意 /
    # フォルダ信頼 / bypass 確認) を出す。tmux の pane には答える人がいないので、
    # 起動前に「済んだこと」にしておく。workspace ごとの信頼も先に入れる。
    # トークンがあるときは Dispatcher も <session>/dispatcher を CLAUDE_CONFIG_DIR にして起動する
    # (下の dispatcher window の起動行)。worker と同じく生成物の dir なので、同じ準備をここでする。
    # $WORKER_CONFIG_DIR 直下の settings.json / .claude.json はユーザーの持ち物なので書かない (PR #121 B2)。
    WORKER_CONFIG_DIR="$WORKER_CONFIG_DIR" SESSION_NAME="$SESSION_NAME" WORKSPACE="$WORKSPACE" SCRIPT_DIR="$SCRIPT_DIR" \
        INIT_DISPATCHER_DIR="$CLAUDE_WORKER_NO_ASK" python3 -c "
import json, os, pathlib, shlex, subprocess


def project_keys(d):
    # git worktree で起動すると Claude Code は main repo のルートを project 設定の key にする (SQUAD-331)。
    keys = [d]
    try:
        out = subprocess.run(['git', '-C', d, 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                             capture_output=True, text=True, check=True).stdout.strip()
        main = str(pathlib.Path(out).parent)
        if out and main not in keys:
            keys.append(main)
    except (OSError, subprocess.CalledProcessError):
        pass
    return keys


base = pathlib.Path(os.environ['WORKER_CONFIG_DIR'])
# ~/.claude.json の user MCP は worker からは見えない。worker が使う kioku_mesh だけ写す。
try:
    src = json.loads(pathlib.Path.home().joinpath('.claude.json').read_text())
    kioku = src['mcpServers']['kioku_mesh']
except (OSError, ValueError, KeyError, TypeError):
    kioku = None
cfg_dirs = [base / os.environ['SESSION_NAME'] / f'w{n}' for n in (1, 2, 3)]
if os.environ['INIT_DISPATCHER_DIR'] == '1':
    cfg_dirs.append(base / os.environ['SESSION_NAME'] / 'dispatcher')
for cfg_dir in cfg_dirs:
    cfg_dir.mkdir(parents=True, exist_ok=True)
    # statusLine は repo の statusline.py を絶対パスで指す (相対だとディレクトリ構成に依存する, #105)。
    settings = json.loads((base / 'settings.base.json').read_text())
    script = pathlib.Path(os.environ['SCRIPT_DIR']) / 'scripts' / 'statusline.py'
    settings['statusLine'] = {'type': 'command', 'command': 'python3 ' + shlex.quote(str(script))}
    (cfg_dir / 'settings.json').write_text(json.dumps(settings, indent=2, ensure_ascii=False) + '\n')
    state = cfg_dir / '.claude.json'
    try:
        data = json.loads(state.read_text())
    except (OSError, ValueError):
        data = {}
    data['hasCompletedOnboarding'] = True
    projects = data.setdefault('projects', {})
    # CLAUDE.md が ~/.claude 配下を import していると、外部 import の許可確認でも止まる。
    # worker からは ~/.claude の skills も見えないので、読み込まない側で確認済みにしておく。
    for d in dict.fromkeys(k for b in (os.environ['WORKSPACE'], os.environ['SCRIPT_DIR']) for k in project_keys(b)):
        proj = projects.setdefault(d, {})
        proj['hasTrustDialogAccepted'] = True
        proj['hasClaudeMdExternalIncludesWarningShown'] = True
        proj.setdefault('hasClaudeMdExternalIncludesApproved', False)
    if kioku:
        data.setdefault('mcpServers', {})['kioku_mesh'] = kioku
    state.write_text(json.dumps(data, indent=2))
    state.chmod(0o600)
" || {
        echo "エラー: $WORKER_CONFIG_DIR の初期化に失敗しました" >&2
        exit 1
    }
fi
# Opencode worker は Skill を ~/.claude/skills から skills.paths 経由で読む。
# 未設定だと recommended_skills が黙って無視されるだけで失敗が見えないため、警告する。
if [ "$ANY_OPENCODE" = "1" ]; then
    OC_CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/opencode/opencode.json"
    if ! grep -q '"skills"' "$OC_CONFIG" 2>/dev/null; then
        echo "警告: $OC_CONFIG に skills.paths がありません。" >&2
        echo "      Opencode worker が Skill を読めません。以下を追記してください:" >&2
        echo '      "skills": { "paths": ["'"$HOME"'/.claude/skills"] }' >&2
    fi
fi

# --- fresh clone 対応: settings.local.json の自動生成 ---
# .claude/settings.local.json は個人パス・MCP allow リストを含むため gitignore 対象。
# fresh clone には存在しないため、無ければ .example から生成する。
# (claude CLI は --settings に存在しないパスを渡すと即エラー終了するため必須)
SETTINGS_FILE="$SCRIPT_DIR/.claude/settings.local.json"
SETTINGS_EXAMPLE="$SCRIPT_DIR/.claude/settings.local.json.example"
if [ ! -f "$SETTINGS_FILE" ]; then
    if [ -f "$SETTINGS_EXAMPLE" ]; then
        echo "初回起動: $SETTINGS_EXAMPLE から $SETTINGS_FILE を生成します（{SQUAD_ROOT} を実パスに置換）..."
        mkdir -p "$(dirname "$SETTINGS_FILE")"
        # sed は clone 先パス ($SCRIPT_DIR) に & | " 等の特殊文字が含まれると壊れるため
        # python3/json で置換する。テンプレート自体は {SQUAD_ROOT} を含む plain な
        # 文字列のまま json.load でパースし、パース後の Python オブジェクトツリー上で
        # 文字列置換してから json.dump で書き戻す（生テキストに対する置換だと、置換後の
        # パスに " が含まれる場合 JSON の引用符と衝突して invalid JSON になるため、
        # 必ずパース後に置換すること — json.dump が改めて正しくエスケープする）
        SETTINGS_EXAMPLE_PATH="$SETTINGS_EXAMPLE" SETTINGS_FILE_PATH="$SETTINGS_FILE" SQUAD_ROOT_PATH="$SCRIPT_DIR" python3 -c "
import json
import os

src = os.environ['SETTINGS_EXAMPLE_PATH']
dst = os.environ['SETTINGS_FILE_PATH']
root = os.environ['SQUAD_ROOT_PATH']

def substitute(obj):
    if isinstance(obj, str):
        return obj.replace('{SQUAD_ROOT}', root)
    if isinstance(obj, list):
        return [substitute(x) for x in obj]
    if isinstance(obj, dict):
        return {k: substitute(v) for k, v in obj.items()}
    return obj

with open(src, 'r', encoding='utf-8') as f:
    data = json.load(f)
data = substitute(data)
with open(dst, 'w', encoding='utf-8') as f:
    json.dump(data, f, indent=4, ensure_ascii=False)
    f.write('\n')
" || {
            echo "エラー: settings.local.json.example の生成に失敗しました（python3/json を確認してください）"
            exit 1
        }
    else
        echo "エラー: $SETTINGS_FILE も $SETTINGS_EXAMPLE も見つかりません。"
        echo "  .claude/settings.local.json.example を確認してください。"
        exit 1
    fi
fi

# --- fresh clone 対応: queue/ dashboards/ の scaffold ---
# queue/ dashboards/ dashboard.md は .gitignore 対象のため fresh clone には存在しない。
# queue/templates 配下の中身（task.yaml, report.yaml）はここでは生成しない（別管理）。
mkdir -p "$SCRIPT_DIR/queue/projects" "$SCRIPT_DIR/queue/templates"
mkdir -p "$SCRIPT_DIR/dashboards"
if [ "$ENABLE_CODEX" = "1" ]; then
    WORKER4_ROW="| Worker 4 | w4 | Codex | - | 待機 | - |"
else
    WORKER4_ROW="| Worker 4 | w4 | Codex | - | 無効 (SQUAD_ENABLE_CODEX=0) | - |"
fi
# worker ごとの Agent 表記 (dashboard / dispatcher.md の両方で使う)
worker_agent_label() {
    case "${WORKER_AGENTS[$1]}" in
        opencode) echo "Opencode ($OPENCODE_MODEL)" ;;
        claude-local) echo "Claude Code ($LOCAL_MODEL)" ;;
        *) echo "Claude (Sonnet)" ;;
    esac
}
WORKER_ROWS=""
for n in 1 2 3; do
    WORKER_ROWS="${WORKER_ROWS}| Worker $n | w$n | $(worker_agent_label "$n") | - | 待機 | - |
"
done
if [ ! -f "$SCRIPT_DIR/dashboard.md" ]; then
    cat > "$SCRIPT_DIR/dashboard.md" <<DASHEOF
# マルチPJ ダッシュボード (Index)

このファイルは全プロジェクトの俯瞰用 index。各 PJ の詳細は \`dashboards/<project>.md\` を参照。
squad 起動時に自動生成された初期ファイルです。Dispatcher が実タスク開始時に更新します。

## Worker ステータス

| Worker | Window | Agent | 現在のPJ | 状態 | 直近の完了タスク |
|--------|------|-------|----------|------|------------|
${WORKER_ROWS}$WORKER4_ROW
DASHEOF
fi

# --- SQUAD_OWNED_PROJECTS: 起動 session が担当する project の .squad_session マーカーを自動整備 ---
# 未指定 (既定) ならマーカーには一切触れない (後方互換)。
# 使い方: カンマ区切りで複数 project を指定できる。
#   例: SQUAD_OWNED_PROJECTS=squad,note ./start.sh ~/work
# 既に別 session を指すマーカーがある project は無警告で奪わない (スキップ + 警告表示)。
# queue/projects/<pj> が無ければ tasks/ reports/ ごと新規作成する (-p は「この session が
# 担当する」という明示指定なので、存在しないだけで担当 0 件のまま idle 起動させない)。
#
# -p / env とも未指定で、この session を指すマーカーが 1 つも無い場合は対話端末なら聞く。
# 担当 0 件のまま起動すると watcher が idle になり、Dispatcher が全 project を
# claim しにいく事故につながるため (空 Enter で従来通りスキップできる)。
if [ -z "${SQUAD_OWNED_PROJECTS:-}" ] && [ -t 0 ] \
    && ! grep -qsx "$SESSION_NAME" "$SCRIPT_DIR"/queue/projects/*/.squad_session 2>/dev/null; then
    read -rp "session '$SESSION_NAME' の担当 project (カンマ区切り、空で skip): " SQUAD_OWNED_PROJECTS
fi
if [ -n "${SQUAD_OWNED_PROJECTS:-}" ]; then
    IFS=',' read -ra _OWNED_PJS <<< "$SQUAD_OWNED_PROJECTS"
    for _pj in "${_OWNED_PJS[@]}"; do
        _pj="$(echo "$_pj" | xargs)"
        [ -z "$_pj" ] && continue
        # project 名はディレクトリ名 1 つぶん。typo で queue/projects の外や隠しディレクトリを
        # 掘らないよう、パス区切りと先頭ドット (. / .. 含む) を弾く。
        case "$_pj" in
            */* | .*)
                echo "[WARN] SQUAD_OWNED_PROJECTS: project 名 '$_pj' は不正です (/ と先頭ドットは使えません)。スキップします"
                continue
                ;;
        esac
        _pj_dir="$SCRIPT_DIR/queue/projects/$_pj"
        if [ ! -d "$_pj_dir" ]; then
            mkdir -p "$_pj_dir/tasks" "$_pj_dir/reports"
            echo "project '$_pj' の queue ディレクトリを新規作成しました ($_pj_dir)"
        fi
        _marker="$_pj_dir/.squad_session"
        if [ -f "$_marker" ]; then
            _existing="$(head -n1 "$_marker" | tr -d '[:space:]')"
            if [ -n "$_existing" ] && [ "$_existing" != "$SESSION_NAME" ]; then
                if command -v tmux >/dev/null 2>&1 && ! tmux has-session -t "$_existing" 2>/dev/null; then
                    echo "project '$_pj' の .squad_session は停止済み session '$_existing' が保持していたため '$SESSION_NAME' に引き継ぎました"
                else
                    echo "警告: queue/projects/$_pj/.squad_session は既に '$_existing' が担当中です。上書きするには手動で編集してください"
                    continue
                fi
            fi
        fi
        echo "$SESSION_NAME" > "$_marker"
        echo "project '$_pj' の .squad_session を '$SESSION_NAME' に設定しました"
    done
fi

# --- Dispatcher / worker に渡す --settings の JSON ---
# settings.local.json に次を足した JSON を --settings に渡す (settings.local.json 自体は書き換えない)。
# - statusLine: squad 用 status line (scripts/statusline.py, #105)。worker ID・モデル・ctx・task_id を出し、
#   同じ値を squad/state/<worker>.json に書く。--settings は ~/.claude/settings.json より優先されるので、
#   個人の statusLine を書き換えずに squad の pane だけ差し替わる。Dispatcher には SQUAD_WORKER_ID が
#   無いので --name dispatcher で名前を渡す。
# - disableRemoteControl (worker だけ, SQUAD-279): RC セッションが増殖する問題への対応。claude CLI の
#   disableRemoteControl 設定 (公式: https://code.claude.com/docs/en/settings-reference#disableremotecontrol)。
#   Dispatcher はこの対象外。ユーザーが外部 (claude.ai/code や モバイルアプリ) から Dispatcher に直接
#   繋ぎたい場合があるため据え置き。SQUAD_ENABLE_RC=1 で worker も含めて RC を有効化できる (既定は 0 = off)。
ENABLE_RC="${SQUAD_ENABLE_RC:-0}"
# Dispatcher に打たせない Bash。理由は instructions/dispatcher.md の禁止事項
# (pkill -f watch.sh は全セッションの watcher と自分の bash -c まで殺す。gh の --search は repo スコープを無視する。
# merge は人間が持つ)。
DISPATCHER_DENY='["Bash(pkill -f*watch*)", "Bash(gh issue list*--search*)", "Bash(gh pr list*--search*)", "Bash(gh pr merge*)"]'
_settings_json() {
    # $1: statusline.py に渡す追加引数 (空可)、$2: 1 なら disableRemoteControl を足す、$3: 足す deny (JSON の list、空可)
    SETTINGS_FILE_PATH="$SETTINGS_FILE" STATUSLINE_SCRIPT="$SCRIPT_DIR/scripts/statusline.py" \
        STATUSLINE_ARGS="$1" DISABLE_RC="$2" EXTRA_DENY="${3:-[]}" python3 -c "
import json
import os
import shlex

with open(os.environ['SETTINGS_FILE_PATH'], encoding='utf-8') as f:
    data = json.load(f)
cmd = 'python3 ' + shlex.quote(os.environ['STATUSLINE_SCRIPT'])
if os.environ['STATUSLINE_ARGS']:
    cmd += ' ' + os.environ['STATUSLINE_ARGS']
data['statusLine'] = {'type': 'command', 'command': cmd}
if os.environ['DISABLE_RC'] == '1':
    data['disableRemoteControl'] = True
deny = data.setdefault('permissions', {}).setdefault('deny', [])
deny += [d for d in json.loads(os.environ['EXTRA_DENY']) if d not in deny]
print(json.dumps(data))
"
}
_disable_rc=1
[ "$ENABLE_RC" = "1" ] && _disable_rc=0
DISPATCHER_SETTINGS_JSON="$(_settings_json '--name dispatcher' 0 "$DISPATCHER_DENY")" && WORKER_SETTINGS_JSON="$(_settings_json '' "$_disable_rc")" || {
    echo "エラー: Dispatcher / worker 用 settings JSON の生成に失敗しました" >&2
    exit 1
}

# --- worker の種類を state に残す (ADR 0011 の 5.) ---
# watchd が途中の /clear を当てるかの判定に使う。pane タイトルは Claude Code が上書きし、config.json は
# w1-w3 を常に claude と書くので、どちらも使えない。書けなくても起動は止めない (watchd は区切らない側に倒す)。
AGENTS_STATE_DIR="${SQUAD_STATE_DIR:-$SCRIPT_DIR/squad/state}"
AGENTS_FILE="$AGENTS_STATE_DIR/agents-$SESSION_NAME.json"
AGENTS_FILE="$AGENTS_FILE" W1="${WORKER_AGENTS[1]}" W2="${WORKER_AGENTS[2]}" W3="${WORKER_AGENTS[3]}" python3 -c "
import json, os, pathlib
path = pathlib.Path(os.environ['AGENTS_FILE'])
path.parent.mkdir(parents=True, exist_ok=True)
tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
tmp.write_text(json.dumps({f'w{n}': os.environ[f'W{n}'] for n in (1, 2, 3)}) + '\n')
os.replace(tmp, path)
" || echo "警告: $AGENTS_FILE を書けませんでした (watchd は途中の /clear を当てません)" >&2

# SQUAD_DRY_RUN=1: settings/scaffold の pre-flight のみ実行して tmux には触れずに終了
# (fresh clone 検証・CI での再利用向け。既存の tmux 起動セッションを巻き込まずに検証できる)
if [ "${SQUAD_DRY_RUN:-0}" = "1" ]; then
    echo "SQUAD_DRY_RUN=1: pre-flight (settings/scaffold) のみ実行して終了します"
    echo "DISPATCHER_SETTINGS_JSON=$DISPATCHER_SETTINGS_JSON"
    echo "WORKER_SETTINGS_JSON=$WORKER_SETTINGS_JSON"
    exit 0
fi

# 各エージェントのパーミッション設定
# kioku-mesh MCP (共有プロジェクト知識) を摩擦なく使えるよう allowlist に含める
KIOKU_TOOLS="mcp__kioku_mesh__search_memory mcp__kioku_mesh__get_memory mcp__kioku_mesh__save_observation"
DISPATCHER_TOOLS="Read Write Edit Bash(tmux:*) mcp__kioku_mesh__search_memory mcp__kioku_mesh__get_memory"
WORKER_TOOLS="Read Write Edit Grep Glob Bash Task $KIOKU_TOOLS"

# --- instructions/*.md のプレースホルダ展開 (--append-system-prompt 用) ---
# sed の s/// や bash の ${var//pattern/replacement} は、置換値 ($SCRIPT_DIR) に
# & | " 等が含まれると壊れる（& は「マッチ全体」として再解釈されるため、sed だけで
# なく bash のパラメータ置換でも同様に壊れる）。scripts/render_prompt.py の
# str.replace() はリテラル置換のみを行うため安全。
# コマンド文字列は「今」($SCRIPT_DIR 展開込みで) 組み立て、実際の展開処理自体は
# 各 pane 起動時に走る (元の sed 方式と同じタイミング設計)。$SCRIPT_DIR 等の値は
# printf '%q' で pane 側シェルにとって安全な形にエスケープしてから埋め込む。
RENDER_SCRIPT_Q="$(printf '%q' "$SCRIPT_DIR/scripts/render_prompt.py")"
DISPATCHER_MD_Q="$(printf '%q' "$SCRIPT_DIR/instructions/dispatcher.md")"
WORKER_MD_Q="$(printf '%q' "$SCRIPT_DIR/instructions/worker.md")"
CODEX_MD_Q="$(printf '%q' "$SCRIPT_DIR/instructions/worker-codex.md")"
SQUAD_ROOT_ARG_Q="$(printf '%q' "SQUAD_ROOT=$SCRIPT_DIR")"
# instructions 内の {SQUAD_SESSION} プレースホルダ用 + pane 内プロセスへの env 伝搬用。
# tmux 既存 server では pane に client の環境変数が継承されないため、
# コマンド行に inline env として埋め込む (DISPATCHER_MODEL と同じ理由)。
SQUAD_SESSION_ARG_Q="$(printf '%q' "SQUAD_SESSION=$SESSION_NAME")"
SESSION_NAME_Q="$(printf '%q' "$SESSION_NAME")"

# tmux send-keys が pane に送るコマンド行そのものに埋め込まれる $SCRIPT_DIR / $WORKSPACE
# / settings の JSON も、render_prompt.py 引数と同様に printf '%q' で
# エスケープしてから使う（raw のままだと & | " ; や改行を含むパスで pane 側シェルの
# パースが壊れる）。%q の出力はそれ自体で shell-safe な1トークンなので、
# 埋め込み側で追加の \"..\" 二重引用符化はしない。
SCRIPT_DIR_Q="$(printf '%q' "$SCRIPT_DIR")"
WORKSPACE_Q="$(printf '%q' "$WORKSPACE")"
DISPATCHER_SETTINGS_Q="$(printf '%q' "$DISPATCHER_SETTINGS_JSON")"
WORKER_SETTINGS_FILE_Q="$(printf '%q' "$WORKER_SETTINGS_JSON")"

# Dispatcher 起動モデルも同様に client (start.sh 実行時) 側で解決してから %q で埋め込む。
# 既存 tmux server では新規 pane に client の環境変数が継承されないため、
# pane 側 shell に ${SQUAD_DISPATCHER_MODEL:-sonnet} をリテラルのまま渡すと
# SQUAD_DISPATCHER_MODEL の上書きが効かない (PR #8 cross-review F1 対応)。
DISPATCHER_MODEL="${SQUAD_DISPATCHER_MODEL:-opus}"
DISPATCHER_MODEL_Q="$(printf '%q' "$DISPATCHER_MODEL")"

# dispatcher.md の {SQUAD_ENABLE_CODEX_NOTE} プレースホルダ用。
# SQUAD_ENABLE_CODEX=0 のときのみ、w4 window (W4) が存在しない旨を Dispatcher の
# system prompt に埋め込む (既定=1 の場合は空文字で何も追記しない)。
if [ "$ENABLE_CODEX" = "1" ]; then
    DISPATCHER_CODEX_NOTE=""
else
    DISPATCHER_CODEX_NOTE="この環境では Codex W4 は無効です (SQUAD_ENABLE_CODEX=0)。設計レビュー / cross-review も Claude W1-W3 に振ってください。"
fi
DISPATCHER_CODEX_NOTE_ARG_Q="$(printf '%q' "SQUAD_ENABLE_CODEX_NOTE=$DISPATCHER_CODEX_NOTE")"

# worker.md の {WORKER_AGENT} / {WORKER_AGENT_NOTE} プレースホルダ用。
# Claude worker は従来通り (note は空)。Opencode worker は Skill ツールや
# verifier サブエージェントが無いため、その差分だけを note で上書きする。
WORKER_AGENT_ARG_CLAUDE_Q="$(printf '%q' 'WORKER_AGENT=claude') $(printf '%q' 'WORKER_AGENT_NOTE=')"
# Opencode worker への追加指示は instructions/worker-qwen.md に置く。
# start.sh に長い日本語文字列を埋めると差分が読めず、実測で分かった振る舞いを
# 足すたびに shell のエスケープを気にすることになるため、ファイルに分けた。
# 中身は worker.md の {WORKER_AGENT_NOTE} 位置に差し込まれる。
WORKER_QWEN_MD="$SCRIPT_DIR/instructions/worker-qwen.md"
if [ "$ANY_OPENCODE" = "1" ] && [ ! -f "$WORKER_QWEN_MD" ]; then
    echo "エラー: $WORKER_QWEN_MD がありません (opencode worker に必須)" >&2
    exit 1
fi
if [ -f "$WORKER_QWEN_MD" ]; then
    OPENCODE_WORKER_NOTE="$(python3 "$SCRIPT_DIR/scripts/render_prompt.py" "$WORKER_QWEN_MD" \
        "LOCAL_MODEL=$OPENCODE_MODEL" "SQUAD_ROOT=$SCRIPT_DIR")"
else
    OPENCODE_WORKER_NOTE=""
fi

# Opencode の --prompt は system prompt ではなく「最初のユーザ発言」として届くため、
# worker.md をそのまま渡すと起動直後に 1 ターン走る。実測では queue/ を勝手に漁って
# 過去タスクの手順 (git push / gh pr) まで読み込みにいったため、--auto と組み合わせると
# 誤発火の危険がある。そこで指示本文は事前レンダリングしたファイルに置き、--prompt には
# 「読んで待機しろ」という短い bootstrap だけを渡す。
opencode_prompt_file() { echo "$SCRIPT_DIR/squad/state/worker$1-opencode-instructions.md"; }
# 文面は notify-worker.sh --clear (/new 後の再 bootstrap) と共有するため別ファイルに置く (#71)。
opencode_bootstrap() { "$SCRIPT_DIR/scripts/opencode-bootstrap.sh" "$1"; }

# dispatcher.md 用。Opencode で動いている worker がいるときだけ routing の注意を足す。
OPENCODE_WORKERS=""
for n in 1 2 3; do
    case "${WORKER_AGENTS[$n]}" in
        opencode | claude-local) OPENCODE_WORKERS="${OPENCODE_WORKERS}W$n " ;;
    esac
done
if [ -n "$OPENCODE_WORKERS" ]; then
    DISPATCHER_OPENCODE_NOTE="**${OPENCODE_WORKERS%% }はローカル LLM で動いている**。\
task YAML の \`agent\` は worker 表の Agent 欄に合わせる (Opencode なら \`opencode\`、\
Claude Code + ローカルモデルなら \`claude\`)。振ってよいのは仕様が確定していて \
機械検証できる \`verify:\` があるタスク。設計判断そのものや、仕様が固まっていない調査は \
Claude worker か W4 に振ること。成果物は自己申告の pass を信用せず、必ず verify の実走結果で \
裏取りしてから merge 判断する (scripts/verify-task.sh を使う。**検証は author と別系統の \
モデルで行うこと**。ローカル LLM の成果をローカル LLM で検証すると死角を共有する)。\
recommended_skills は通常どおり書いてよい (~/.claude/skills を skills.paths で共有済み)。"
else
    DISPATCHER_OPENCODE_NOTE=""
fi
WORKER_ROWS_ARG_Q="$(printf '%q' "SQUAD_WORKER_ROWS=$WORKER_ROWS")"
OPENCODE_NOTE_ARG_Q="$(printf '%q' "SQUAD_OPENCODE_WORKER_NOTE=$DISPATCHER_OPENCODE_NOTE")"

# --- 起動行は短い 1 行で送る (SQUAD-325) ---
# 起動直後の pane は bash がまだ .bashrc を読んでいて readline を始めておらず、端末は canonical
# mode のまま入力を貯める。canonical mode の行バッファは 4096 バイト (N_TTY_BUF_SIZE) で、
# 4096 バイト目以降は改行まで捨てられる。dispatcher / w1-w3 の起動行は 4.3〜4.7KB あるため、
# send-keys で丸ごと送ると途中で切れ、閉じていない引用符のせいで bash が続きの入力待ち (>) で
# 止まることがある (2026-11-18 に dispatcher で発生)。readline の準備が間に合えば切れないので
# 起きたり起きなかったりする。
# そこで起動行はファイルに書き、pane には「. <ファイル>」だけを送る。source なので pane の
# 対話シェルで直接打った場合と同じに動く (cd も残り、前面プロセスも claude / codex のまま)。
# 起動用ファイルには秘匿値を書かない (SQUAD-332)。OAuth トークンも claude-local の ANTHROPIC_AUTH_TOKEN も、
# pane が source した時点で 600 のトークンファイルから $(cat) で読む。start.sh が SIGKILL されたときや
# 後始末の子が死んだときにファイルが残っても、トークンは漏れない。ファイル自体も 600 で作る。
# 後始末は掃除が目的で、3 段ある:
#   1. pane が読み込んだら最初の行で自分を消す (source は実行前にファイル全体を読むので、消しても続きは走る)。
#   2. start.sh が途中で止まったら (send-keys の失敗を含む)、EXIT trap が作ったファイルをすべて消す。
#   3. 送り終えたら、時限付きの子プロセスが SQUAD_LAUNCH_FILE_TTL 秒 (既定 3600) 後に残りを消す。
#      pane が読む前に死んだときの分。TTL は pane の準備完了を見ないので、.bashrc の遅い pane が
#      読む前に消して起動を壊さないよう十分長くしてある。
#   これらが効かなくても、同じ session を作り直すときに前回の残りを消す (下の find -delete)。
# 名前は起動ごとに一意 (<window>.XXXXXX) にして、前回の起動の 3. が今回のファイルを消さないようにする。
LAUNCH_DIR="$AGENTS_STATE_DIR/launch-$SESSION_NAME"
LAUNCH_FILE_TTL="${SQUAD_LAUNCH_FILE_TTL:-3600}"
case "$LAUNCH_FILE_TTL" in
    '' | *[!0-9]*)
        echo "エラー: SQUAD_LAUNCH_FILE_TTL は秒数 (0 以上の整数) で指定してください: '$LAUNCH_FILE_TTL'" >&2
        exit 1
        ;;
esac
LAUNCH_FILES=()
_remove_launch_files() {
    if [ "${#LAUNCH_FILES[@]}" -gt 0 ]; then
        command rm -f -- "${LAUNCH_FILES[@]}"
    fi
}
trap _remove_launch_files EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
launch_in_window() {
    # $1: window 名、$2: pane の対話シェルに打たせたいコマンド行
    local f
    (umask 077 && mkdir -p "$LAUNCH_DIR") && chmod 700 "$LAUNCH_DIR" \
        && f="$(mktemp "$LAUNCH_DIR/$1.XXXXXX")" || {
        echo "エラー: 起動用ファイルを $LAUNCH_DIR に作れませんでした" >&2
        exit 1
    }
    LAUNCH_FILES+=("$f")
    # bin/tmux-guard を PATH の先頭に置き、-L / -S の無い tmux kill-server を止める (中身はそのスクリプト参照)
    printf '%s\n%s\n%s\n' 'command rm -f -- "${BASH_SOURCE[0]}"' \
        "export PATH=$(printf '%q' "$SCRIPT_DIR/bin/tmux-guard"):\"\$PATH\"" "$2" >"$f" || {
        echo "エラー: 起動用ファイル $f を書けませんでした" >&2
        exit 1
    }
    tmux send-keys -t "$SESSION_NAME:$1" ". $(printf '%q' "$f")" Enter
}

# 起動行の先頭に付ける、トークンファイルの確認 (SQUAD-341, PR #123 B2)。起動用ファイルはトークンを $(cat) で
# 読むので、pane が source した時点でファイルが無い・空・読めないと、空のトークンで claude が起動して認証の
# 無い agent が残る。確認に通らなければ、エラーを出して source を return 1 で終わらせ、claude を起動しない
# (source 中の return はそのファイルの読み込みだけを終わらせる)。値は従来どおり $(cat) で読み、ここには出さない。
token_file_guard() {
    local q
    q="$(printf '%q' "$1")"
    printf 'if [ ! -r %s ] || [ ! -s %s ]; then echo "エラー: トークンファイルが無いか、空か、読めません。claude を起動しません:" %s >&2; return 1; fi; ' "$q" "$q" "$q"
}

# claude-local の ANTHROPIC_AUTH_TOKEN の置き場。値は SQUAD_LOCAL_AUTH_TOKEN (既定 sk-local-dummy) で、
# start.sh の環境にしか無く pane には継承されない。起動用ファイルにも argv にも tmux の環境にも載せず、
# OAuth トークンと同じく 600 のファイルに置いて pane 側で $(cat) する。printf は builtin なので
# 書き込みで値が argv に出ることもない。worker の CLAUDE_CONFIG_DIR と同じ <session> の下に置き、
# 起動のたびに書き直す。
LOCAL_AUTH_TOKEN_FILE="$WORKER_CONFIG_DIR/$SESSION_NAME/local-auth-token"
if [ "$ANY_CLAUDE_LOCAL" = "1" ]; then
    (umask 077 && mkdir -p "$(dirname "$LOCAL_AUTH_TOKEN_FILE")" \
        && printf '%s' "$LOCAL_AUTH_TOKEN" >"$LOCAL_AUTH_TOKEN_FILE.tmp" \
        && chmod 600 "$LOCAL_AUTH_TOKEN_FILE.tmp" \
        && mv -f "$LOCAL_AUTH_TOKEN_FILE.tmp" "$LOCAL_AUTH_TOKEN_FILE") || {
        echo "エラー: $LOCAL_AUTH_TOKEN_FILE を書けませんでした" >&2
        exit 1
    }
fi

# 既存セッションがあれば終了
if tmux has-session -t "$SESSION_NAME" 2>/dev/null; then
    echo "既存のセッション '$SESSION_NAME' を終了します..."
    tmux kill-session -t "$SESSION_NAME"
fi

echo "マルチエージェントシステムを起動します..."

# 前回の起動が後始末の前に落ちた (kill -9 等) ときの起動用ファイル。同じ名前の session は
# いま終了させたので、ここに残っているものを読む pane はもう無い。
if [ -d "$LAUNCH_DIR" ]; then
    find "$LAUNCH_DIR" -maxdepth 1 -type f -delete
fi

# エージェントごとに window を作る (#95)。名前は prefix + w の一覧に出る。
#   dispatcher / w1 / w2 / w3 / w4 (Codex, 無効時は作らない) / term / aux
# 以前は 1 window を 7 pane に分けていたが、端末によっては pane が 56 桁 × 26 行しかなく
# 出力の折り返しで読めなかった。全員を一度に見るのは squad web の稼働状況タブが担う。
# 宛先は "<session>:w1" のように window 名で指す (window の番号は base-index で変わるため使わない)。
tmux new-session -d -s "$SESSION_NAME" -n dispatcher -x 220 -y 60
WINDOWS="w1 w2 w3"
[ "$ENABLE_CODEX" = "1" ] && WINDOWS="$WINDOWS w4"
for _w in $WINDOWS term aux; do
    tmux new-window -d -t "$SESSION_NAME:" -n "$_w"
done
# Claude Code / Codex のエスケープシーケンスやプロセス名で window 名が変わると宛先が外れるので止める
for _w in dispatcher $WINDOWS term aux; do
    tmux set-option -w -t "$SESSION_NAME:$_w" automatic-rename off
    tmux set-option -w -t "$SESSION_NAME:$_w" allow-rename off
done

# Pane タイトル (notify-worker.sh が Opencode worker を見分けるのに使う)
tmux select-pane -t "$SESSION_NAME:dispatcher" -T "Dispatcher"
for n in 1 2 3; do
    case "${WORKER_AGENTS[$n]}" in
        opencode) _t="Worker$n (Opencode)" ;;
        claude-local) _t="Worker$n (CC+local)" ;;
        *) _t="Worker$n (Claude)" ;;
    esac
    tmux select-pane -t "$SESSION_NAME:w$n" -T "$_t"
done
if [ "$ENABLE_OPENCODE" = "1" ]; then
    tmux select-pane -t "$SESSION_NAME:term" -T "Opencode (Flash-Next)"
else
    tmux select-pane -t "$SESSION_NAME:term" -T "Terminal"
fi
tmux select-pane -t "$SESSION_NAME:aux" -T "Aux-Shell"
if [ "$ENABLE_CODEX" = "1" ]; then
    tmux select-pane -t "$SESSION_NAME:w4" -T "Worker4 (Codex)"
fi

# term window: Opencode (既定モデル Flash-Next) か汎用 Terminal のいずれか
# Opencode は --add-dir / --append-system-prompt を持たないため、project 位置引数に
# ワークスペースを渡し、カレントディレクトリもワークスペースに合わせる。system prompt
# 注入は不要 (対話 / send-keys での指示受け取り方式)。
if [ "$ENABLE_OPENCODE" = "1" ]; then
    tmux send-keys -t "$SESSION_NAME:term" "cd $WORKSPACE_Q && opencode -m $OPENCODE_MODEL_Q --mini $WORKSPACE_Q" Enter
else
    tmux send-keys -t "$SESSION_NAME:term" "cd $WORKSPACE_Q && echo Terminal ready - $WORKSPACE_Q" Enter
fi

# aux window は汎用シェル
tmux send-keys -t "$SESSION_NAME:aux" "cd $WORKSPACE_Q && echo 'Aux-Shell ready (SSH 等の汎用利用)'" Enter

# dispatcher window: Dispatcher (Claude, スクリプトディレクトリで起動)
# instructions/*.md 内の {SQUAD_ROOT} プレースホルダは起動時に実パスへ展開する
# PONYTAIL_DEFAULT_MODE: ponytail プラグイン導入済み環境でロール別に制御する。
#   Dispatcher は YAML 管理のみでコードを書かないため off、Worker 1-3 は実装担当のため
#   full。プラグイン未導入なら無視されるだけで無害。レベルを変えたい場合はここを編集
#   (lite/full/ultra)。導入手順は docs/ponytail.md 参照。
# トークンがあれば worker と同じ流儀の専用 config dir (<session>/dispatcher) で起動し、
# グローバルの ask ルール (rm 等) で止まらないようにする。権限モードは --settings の auto mode のまま
# (bypass にはしない)。
DISPATCHER_NO_ASK_ENV=""
DISPATCHER_TOKEN_GUARD=""
if [ "$CLAUDE_WORKER_NO_ASK" = "1" ]; then
    DISPATCHER_TOKEN_GUARD="$(token_file_guard "$CLAUDE_TOKEN_FILE")"
    DISPATCHER_NO_ASK_ENV="CLAUDE_CONFIG_DIR=$(printf '%q' "$WORKER_CONFIG_DIR/$SESSION_NAME/dispatcher") CLAUDE_CODE_OAUTH_TOKEN=\"\$(cat $(printf '%q' "$CLAUDE_TOKEN_FILE"))\" "
fi
launch_in_window dispatcher "${DISPATCHER_TOKEN_GUARD}cd $SCRIPT_DIR_Q && SQUAD_SESSION=$SESSION_NAME_Q PONYTAIL_DEFAULT_MODE=off ${DISPATCHER_NO_ASK_ENV}claude --model $DISPATCHER_MODEL_Q --allowedTools \"$DISPATCHER_TOOLS\" --add-dir $WORKSPACE_Q --settings $DISPATCHER_SETTINGS_Q --append-system-prompt \"\$(python3 $RENDER_SCRIPT_Q $DISPATCHER_MD_Q $SQUAD_ROOT_ARG_Q $SQUAD_SESSION_ARG_Q $DISPATCHER_CODEX_NOTE_ARG_Q $WORKER_ROWS_ARG_Q $OPENCODE_NOTE_ARG_Q)\""

# w1-w3 window: Worker 1-3 (Claude, ワークスペースで起動)
# SQUAD_WORKER_ID: squad の hook script が「自分が誰か」を解決するための識別子。
# 無指定でも $TMUX_PANE → config.json 逆引きで動くが、明示する方が確実。
# --settings: worker の cwd が任意の WORKSPACE のため、project hooks が読まれない。
#   SCRIPT_DIR/.claude/settings.local.json を明示ロードして squad の hook を有効化。
for n in 1 2 3; do
    if [ "${WORKER_AGENTS[$n]}" = "claude-local" ]; then
        # Claude Code のまま、モデルだけローカル LLM に向ける。--append-system-prompt も
        # サブエージェントも hook もそのまま効くので、起動の形は claude worker と同じ。
        # 違いは CLAUDE_CONFIG_DIR (ask 回避) と ANTHROPIC_* (ゲートウェイ認証) だけ。
        launch_in_window "w$n" "$(token_file_guard "$LOCAL_AUTH_TOKEN_FILE")cd $WORKSPACE_Q && SQUAD_WORKER_ID=w$n SQUAD_WORKER_AGENT=claude-local SQUAD_SESSION=$SESSION_NAME_Q PONYTAIL_DEFAULT_MODE=full CLAUDE_CONFIG_DIR=$(printf '%q' "$WORKER_CONFIG_DIR/$SESSION_NAME/w$n") ANTHROPIC_BASE_URL=$(printf '%q' "$LOCAL_BASE_URL") ANTHROPIC_AUTH_TOKEN=\"\$(cat $(printf '%q' "$LOCAL_AUTH_TOKEN_FILE"))\" ANTHROPIC_MODEL=$(printf '%q' "$LOCAL_MODEL") ANTHROPIC_SMALL_FAST_MODEL=$(printf '%q' "$LOCAL_MODEL") CLAUDE_CODE_MAX_CONTEXT_TOKENS=$(printf '%q' "$LOCAL_CONTEXT_TOKENS") claude --permission-mode bypassPermissions --add-dir $SCRIPT_DIR_Q --settings $WORKER_SETTINGS_FILE_Q --append-system-prompt \"\$(python3 $RENDER_SCRIPT_Q $WORKER_MD_Q N=$n $SQUAD_ROOT_ARG_Q $SQUAD_SESSION_ARG_Q $WORKER_AGENT_ARG_CLAUDE_Q)\""
    elif [ "${WORKER_AGENTS[$n]}" = "opencode" ]; then
        # 指示本文は先にレンダリングしてファイルへ。--prompt には bootstrap だけを渡す
        # (理由は opencode_bootstrap 定義箇所のコメント参照)。
        _pf="$(opencode_prompt_file "$n")"
        mkdir -p "$(dirname "$_pf")"
        python3 "$SCRIPT_DIR/scripts/render_prompt.py" "$SCRIPT_DIR/instructions/worker.md" \
            "N=$n" "SQUAD_ROOT=$SCRIPT_DIR" "SQUAD_SESSION=$SESSION_NAME" \
            WORKER_AGENT=opencode "WORKER_AGENT_NOTE=$OPENCODE_WORKER_NOTE" >"$_pf"
        # --auto は tmux 越しで承認プロンプトに応答できないため必須
        # (Claude worker の permission-mode 相当)。external_directory が既定 ask のため、
        # これが無いと $SQUAD_ROOT 配下の task YAML すら読めない。
        _bs_q="$(printf '%q' "$(opencode_bootstrap "$n")")"
        # --mini: フルTUI (opentui キャンバス描画) が narrow pane で SIGILL クラッシュ
        # するのを確認したため、軽量な最小インタラクティブUIに切り替えて回避。
        # --auto --prompt での起動と send-keys での対話継続はそのまま使える。
        launch_in_window "w$n" "cd $WORKSPACE_Q && SQUAD_WORKER_ID=w$n SQUAD_SESSION=$SESSION_NAME_Q opencode -m $OPENCODE_MODEL_Q --auto --mini --prompt $_bs_q $WORKSPACE_Q"
    elif [ "$CLAUDE_WORKER_NO_ASK" = "1" ]; then
        # ask を外した claude worker。起動の形は claude-local と同じで、認証だけ OAuth トークン。
        launch_in_window "w$n" "$(token_file_guard "$CLAUDE_TOKEN_FILE")cd $WORKSPACE_Q && SQUAD_WORKER_ID=w$n SQUAD_SESSION=$SESSION_NAME_Q PONYTAIL_DEFAULT_MODE=full CLAUDE_CONFIG_DIR=$(printf '%q' "$WORKER_CONFIG_DIR/$SESSION_NAME/w$n") CLAUDE_CODE_OAUTH_TOKEN=\"\$(cat $(printf '%q' "$CLAUDE_TOKEN_FILE"))\" claude --permission-mode bypassPermissions --allowedTools \"$WORKER_TOOLS\" --add-dir $SCRIPT_DIR_Q --settings $WORKER_SETTINGS_FILE_Q --append-system-prompt \"\$(python3 $RENDER_SCRIPT_Q $WORKER_MD_Q N=$n $SQUAD_ROOT_ARG_Q $SQUAD_SESSION_ARG_Q $WORKER_AGENT_ARG_CLAUDE_Q)\""
    else
        launch_in_window "w$n" "cd $WORKSPACE_Q && SQUAD_WORKER_ID=w$n SQUAD_SESSION=$SESSION_NAME_Q PONYTAIL_DEFAULT_MODE=full claude --allowedTools \"$WORKER_TOOLS\" --add-dir $SCRIPT_DIR_Q --settings $WORKER_SETTINGS_FILE_Q --append-system-prompt \"\$(python3 $RENDER_SCRIPT_Q $WORKER_MD_Q N=$n $SQUAD_ROOT_ARG_Q $SQUAD_SESSION_ARG_Q $WORKER_AGENT_ARG_CLAUDE_Q)\""
    fi
done

# w4 window: Worker 4 (Codex, ワークスペースで起動)
# Codex は --append-system-prompt 相当が無いため、初期 PROMPT として worker-codex.md を渡す。
# --dangerously-bypass-approvals-and-sandbox: tmux 内の信頼環境で完全自律実行 (承認なし)。
#   tmux send-keys / gh / git push 等が無確認で通り、毎ステップの承認待ち停止を解消する。
# SQUAD_WORKER_ID は Codex の hook 機構があれば squad と連携するための識別子 (将来用、Claude hook には未対応)。
# SQUAD_ENABLE_CODEX=0 の場合、codex CLI を使わない環境向けに w4 window 自体を作らない。
if [ "$ENABLE_CODEX" = "1" ]; then
    launch_in_window w4 "cd $WORKSPACE_Q && SQUAD_WORKER_ID=w4 SQUAD_SESSION=$SESSION_NAME_Q codex --cd $WORKSPACE_Q --add-dir $SCRIPT_DIR_Q --dangerously-bypass-approvals-and-sandbox \"\$(python3 $RENDER_SCRIPT_Q $CODEX_MD_Q $SQUAD_ROOT_ARG_Q $SQUAD_SESSION_ARG_Q)\""
fi

# 送り終えた起動用ファイルの後始末を時限付きの子プロセスに渡す (上の「後始末は 3 段」の 3.)。
# 渡したら EXIT trap の対象から外す (最後の tmux attach が失敗しても、pane が読む前に消さないように)。
if [ "${#LAUNCH_FILES[@]}" -gt 0 ]; then
    # shellcheck disable=SC2016  # $1 / $@ は子の bash で展開する
    nohup bash -c 'sleep "$1" && shift && command rm -f -- "$@"' _ "$LAUNCH_FILE_TTL" "${LAUNCH_FILES[@]}" \
        >/dev/null 2>&1 &
    LAUNCH_FILES=()
fi

# 監視デーモン (watcher) をバックグラウンド起動
#   - worker の report YAML を検知して Dispatcher へ自動橋渡し (send-keys 抜けの保険)
#   - 残存承認プロンプトの自動受理 / 停止 worker の Dispatcher 通報
WATCH_LOG="/tmp/${SESSION_NAME}-watch.log"
WATCH_PID_FILE="/tmp/${SESSION_NAME}-watch.pid"
SQUAD_SESSION="$SESSION_NAME" nohup "$SCRIPT_DIR/watch.sh" >"$WATCH_LOG" 2>&1 &
echo "$!" > "$WATCH_PID_FILE"
echo "watcher 起動 (PID $!, log: $WATCH_LOG)"

echo ""
echo "=========================================="
echo "マルチエージェントシステムが起動しました"
echo "=========================================="
echo ""
echo "セッション名: $SESSION_NAME"
echo "ワークスペース: $WORKSPACE"
echo ""
echo "window 構成 (prefix + w で一覧、宛先は $SESSION_NAME:<window 名>):"
echo "  dispatcher: Dispatcher (Claude $DISPATCHER_MODEL, タスク分配)"
for n in 1 2 3; do
    case "${WORKER_AGENTS[$n]}" in
        opencode) echo "  w$n: Worker $n (Opencode, $OPENCODE_MODEL) ← SQUAD_W${n}_AGENT=opencode" ;;
        claude-local) echo "  w$n: Worker $n (Claude Code + $LOCAL_MODEL) ← SQUAD_W${n}_AGENT=claude-local" ;;
        *) echo "  w$n: Worker $n (Claude)" ;;
    esac
done
if [ "$ENABLE_CODEX" = "1" ]; then
    echo "  w4: Worker 4 (Codex, 設計・cross-review 担当)"
else
    echo "  w4: (作らない — SQUAD_ENABLE_CODEX=0。設計・cross-review は Claude W1-W3 に振ってください)"
fi
if [ "$ENABLE_OPENCODE" = "1" ]; then
    echo "  term: Opencode (Flash-Next, デフォルトモデル local/qwen38-flash-next)"
else
    echo "  term: Terminal (汎用シェル)"
fi
echo "  aux: Aux-Shell (汎用 SSH 等)"
echo ""
echo "接続コマンド: tmux attach -t $SESSION_NAME"
echo "終了コマンド: ./stop.sh"
echo ""

# セッションにアタッチ
tmux attach -t "$SESSION_NAME"
