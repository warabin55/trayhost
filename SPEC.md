# trayhost 仕様 v0.3.5

Windows タスクトレイ常駐アプリで個別にコピペ実装されがちな常駐の仕組みを1つのライブラリにまとめる。
各アプリは `pip install` で固定バージョンを取り込み、`tray.toml` 1枚と数十行のコードで常駐化できること。

## 背景（過去の事故と教訓 — 全部この設計に反映すること）

- Tk を複数スレッドで生成・破棄すると tcl86t.dll で Tcl panic → Tk は専用スレッドに常駐、root は1回だけ。
- pystray はメインスレッドで動かす必要がある。トレイループが例外で落ちても作り直す。
- スリープ復帰やエクスプローラ再起動でトレイアイコンが消える（WM_TASKBARCREATED が来ない場合がある）
  → 5秒ごとに NIM_ADD を再送（pystray Win32 実装の `icon._show()` 相当。表示中なら無害でちらつかない）。
- ポート占有を単一起動ロックに使うと Hyper-V/WinNAT の予約で誤検知 → 名前付き Mutex を使う。
- 親が落ちると子が孤児化 → Job Object (KILL_ON_JOB_CLOSE)。uvicorn ランチャーのように孫を作る子は
  CREATE_SUSPENDED で起動して Job に入れてから再開する。
- 停止スクリプトのコマンドライン部分一致 kill で無関係な別プロジェクト・自分のシェルを kill した事故が2回ある。
  → 停止対象は必ず PID + プロセス生成時刻 の組で特定。照合キーが空なら何もせず中止（fail-closed）。
- 日本語入り BOM 無し .ps1 を Windows PowerShell 5.1 が Shift-JIS で読み、照合文字列が空になって全一致 kill。
  → **運用スクリプトは PowerShell で書かない。** すべて `python -m trayhost <cmd>` で提供する。
- PATH 先頭の Python（C:\Python314）に依存が入っていないことがある → 自動起動に使うインタプリタは
  絶対パスで固定し、登録前に必要モジュールの import を実際に試して検証する。
- 停止をファイルフラグで行うと、未起動時に残ったフラグで次回起動が即終了する → 名前付きイベントで停止を要求する。
- 子プロセスの stdout ログがローテーションされず無限に伸びた → 子ログもローテーションする。
- 再起動バックオフが長時間安定稼働後もリセットされなかった → 一定時間安定したらリセット。

## 配置と配布

- Git リポジトリ（`https://github.com/warabin55/trayhost`）。パッケージ名 `trayhost`、`pyproject.toml`（hatchling）。
- Python >= 3.11（tomllib を使う）。依存: `pystray`, `Pillow`, `psutil`。Windows 専用。
- 各アプリは固定バージョンで取り込む: requirements.txt に
  `trayhost @ git+https://github.com/warabin55/trayhost.git@v0.3.5`。editable インストールはしない
  （1か所の変更が全常駐に一斉に波及するのを避ける）。
- `trayhost.__version__` を持つ。

## アプリ設定 `tray.toml`（アプリのプロジェクトルートに置く）

```toml
[app]
id = "rnoisecanceller"        # 必須。[a-z0-9_-]+。Mutex/イベント/ログ/PIDファイル名に使う
name = "RNoiseCanceller"      # 表示名（ツールチップ・通知タイトル）
letter = "N"                  # アイコンに描く1文字
icon = "assets/icon.ico"      # 任意: アプリ画像を 64x64 に縮小し、右下 (36,36,62,62) に状態色の丸バッジを重ねる（読めなければ letter アイコン）

[run]
python = ".venv/Scripts/pythonw.exe"   # プロジェクトルートからの相対 or 絶対
module = "rnc"                          # `pythonw -m <module> <args...>` で起動。script = "x.py" も可（どちらか一方）
args = ["tray"]
required_modules = ["numpy", "sounddevice", "pystray", "PIL", "trayhost"]

[task]
name = "RNoiseCanceller"      # タスクスケジューラ名。省略時は app.name
watchdog_minutes = 5          # 0 でウォッチドッグ無効
```

`trayhost.config.load(project_dir) -> AppConfig`（dataclass）。検証エラーは分かりやすい例外。
project_dir は tray.toml のあるディレクトリ。ログは `<project>/logs/<id>.log`、PID ファイルは `<project>/logs/<id>.pid`。

## Python API

### 低レベル部品（`trayhost.win32` ほか。単体で使える）

- `SingleInstance(app_id)`: `Local\trayhost.<id>.singleton` の Mutex。コンテキストマネージャ。
  既に存在 → `AlreadyRunning` 例外。CreateMutex が NULL ならエラー。終了時 CloseHandle。
- `StopEvent(app_id)`: 名前付き manual-reset イベント `Local\trayhost.<id>.stop`。
  所有側 `.wait_thread(callback)` で待機スレッドを起こす。外部側 `trayhost.win32.signal_stop(app_id) -> bool`（存在しなければ False）。
- `JobObject()`: KILL_ON_JOB_CLOSE。`.assign_current_process()`、`.spawn(args, **popen_kwargs)` は
  CREATE_SUSPENDED|CREATE_NO_WINDOW で起動 → Job に割り当て → 再開 して Popen を返す。
- `pidfile.write(path)` / `pidfile.read(path) -> PidRecord | None` / `pidfile.remove_if_own(path)`。
  JSON `{pid, create_time, exe, argv, app_id}`。create_time は psutil の値。tmp+os.replace で原子的に書く。
- `pidfile.find_live(path) -> psutil.Process | None`: PID が生存し、create_time が記録と 1 秒以内で一致する場合のみ返す。
- `logs.setup(app_id, log_dir, level=INFO) -> Logger`: RotatingFileHandler 1MB×3 UTF-8 をルートに1回だけ付ける
  （二重呼び出しでハンドラ重複しない）。sys.excepthook と threading.excepthook をログに流す。
  sys.stdout/stderr が None・閉鎖済み・書き込み不能・無効な fd・NUL の場合は logging に流すライターに差し替える。
  CLI の start/restart による NUL 出力も対象。Windows では GetFileType と GetConsoleMode で判定する。
  コンソール・パイプ・ファイル、fd のない書き込み可能なオブジェクトは保持し、二重に包まない。
  デバイス判定の例外時は、意図的なリダイレクトを保持するため差し替えない。
- `logs.RotatingFileWriter(path, max_bytes=5MB, backups=1)`: 子プロセス出力の受け口（行単位で書き、サイズ超過でローテーション）。

### ワーカー

- `ThreadWorker(target)`: `target(stop: threading.Event, ctx: WorkerContext)` を daemon でないスレッドで実行。
  例外で落ちたら `ctx` 経由で状態 error にし、バックオフ（5,10,30,60 秒）で再実行。60 秒以上動いた後に落ちたらバックオフをリセット。
  stop がセットされたら再実行しない。`.join(timeout)`。
- `ChildSupervisor(argv, cwd, env, log_path, health=None)`: JobObject.spawn で子を起動、stdout/stderr を
  RotatingFileWriter へ。終了検知でバックオフ再起動（同上のリセット規則）。`health: Callable[[], bool] | None`
  が与えられたら 10 秒ごとに呼び、起動後 grace 秒（既定 120）以降に連続 3 回 False なら再起動。
  `restart()`（意図的再起動。バックオフに数えない）、`stop()`（terminate→3 秒→kill、ツリーごと）。
  `trayhost.health.http_ok(url, timeout=3)` ヘルパーを用意。
- `WorkerContext`: ワーカーからトレイへ状態を伝える。`set_state(name, detail="")`, `notify(message, key=None)`。

### トレイ `TrayApp`

```python
from trayhost import TrayApp, Color
app = TrayApp(config, states={"running": Color.OK, "bypass": Color.IDLE, "retry": Color.WARN, "error": Color.ERROR},
              initial_state="retry")
app.add_menu("バイパス", action=..., checked=lambda: ..., default=False)
app.add_separator()
# 「ログを開く」「ログフォルダを開く」「終了」は TrayApp が末尾に自動で付ける
app.run(worker)   # メインスレッドでブロック。worker は ThreadWorker/ChildSupervisor/None
```

- **標準パレット** `trayhost.Color`（全アプリで見た目を揃えるため、アプリは原則これだけを使う。
  PIL の色名 "seagreen"/"crimson" 等は使わない — speaches だけ緑の色味が違っていた反省）:
  `OK=(46,204,113)` 正常 / `WARN=(241,196,15)` 起動中・再試行中 / `ERROR=(231,76,60)` 異常 /
  `IDLE=(149,165,166)` 停止・バイパス / `INFO=(52,152,219)` 任意の補助状態。
  states に任意の RGB タプルも渡せるが、文字列の色名は受け付けない（ValueError）。
- 状態ごとに色付きの丸 + 白文字 letter の 64x64 アイコンを PIL で描画（キャッシュ）。丸は (4,4,60,60)。
  文字は `ImageFont.truetype("segoeuib.ttf", 36)`（失敗したら `ImageFont.load_default(size=36)`、それも
  不可なら load_default()）で、`draw.text((32, 32), letter, anchor="mm")` により中央揃え
  （既存アプリは座標を手で調整していて位置がバラバラだった）。
  ツールチップは `"{name}: {state} {detail}"`（Windows の 127 文字制限で切り詰め）。状態が変わったときだけ更新。
- メニューのアクションは呼び出したスレッドで直接実行せず、内部のコマンドキューに積み、専用のディスパッチスレッドで実行
  （pystray のコールバックスレッドを塞がない）。メニュー項目の `checked`/`enabled`/動的テキストは callable 可。
- 5 秒ごとにアイコン存在保証（NIM_ADD 再送）。トレイループが例外で抜けたら 5 秒後に作り直す。
- `notify(message, key=None)`: pystray のバルーン通知。同じ key は状態が変わるまで（`clear_notify(key)` まで）1回だけ。
- `run()` が担うこと: logs.setup → SingleInstance（AlreadyRunning ならログに書いて終了コード 0）→
  pidfile.write → StopEvent 待機（シグナルで終了）→ worker 開始 → トレイ。
  終了処理: worker 停止（タイムアウト付き）→ トレイ停止 → pidfile.remove_if_own。`os._exit` は使わず正常にアンワインド。
  ただし worker が 10 秒以内に止まらない場合のみ、ログに残して `os._exit(1)`。
- Tk が必要なアプリ向けに `trayhost.tk.TkThread`: Tk root を専用スレッドで1回だけ作り、`call(fn)` で
  キュー経由実行（200ms poll）、mainloop が死んだら作り直す。v0.1 では最小実装でよい（RNC は使わない）。

## CLI `python -m trayhost <command> [--project DIR]`

`--project` 省略時はカレントディレクトリ。すべて ASCII 以外を含んでよい（Python なので文字コード事故なし）。
終了コード: 成功 0、失敗 1。出力は日本語で簡潔に。

- `check`: tray.toml を検証し、`run.python` が存在するか、`required_modules` を実際に import できるか
  （`run.python` の隣の python.exe でサブプロセス実行）を表示。
- `install`: check が通らなければ登録しない。タスクスケジューラ用 XML を生成し
  `schtasks /create /tn <task.name> /xml <tmp> /f` で登録（管理者不要の形）。内容:
  - トリガー: 現在ユーザーの LogonTrigger（Enabled、UserId。Repetition なし）。watchdog_minutes>0 なら
    別の TimeTrigger（Repetition、StartBoundary、Enabled の順）を追加する。StartBoundary は XML 生成時の
    ローカル時刻（タイムゾーンなし、秒精度の ISO 形式）。Repetition は間隔 N 分、StopAtDurationEnd=false、
    Duration なしで無期限反復し、インストール後は次のログオンを待たずに動作する。0 なら TimeTrigger / Repetition なし。
  - Principal: 現在ユーザー、InteractiveToken、LeastPrivilege
  - Settings: MultipleInstancesPolicy=IgnoreNew、ExecutionTimeLimit=PT0S、DisallowStartIfOnBatteries=false、
    StopIfGoingOnBatteries=false、StartWhenAvailable=true、RestartOnFailure 1分×999
  - Action: `run.python` の絶対パス、引数 `-m module args...`（または script 絶対パス）、WorkingDirectory=project
  - XML は UTF-16 で書く（schtasks の要求）。
  `--start` を付けたら登録直後に `schtasks /run`。
- `uninstall`: `stop` を実行してからタスク削除（存在しなければスキップ）。
- `stop [--timeout 15]`: PID ファイル → find_live で本人確認 → signal_stop → timeout まで待機 →
  まだ生きていれば find_live で再確認したうえでプロセスツリーを kill。PID ファイルが無い/不一致なら
  「停止対象なし」と表示して何も kill しない（コマンドライン一致による fallback は**実装しない**）。
  app.id が空なら中止。
- `start`: 既に生存していれば何もしない。そうでなければ `run.python` で切り離して起動
  （DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP、cwd=project）。
- `restart`: stop → start。
- `status`: 生存（PID, 起動時刻）、タスク登録有無、ログ末尾 10 行。
- `new <dir> --id ID --name NAME`: 雛形生成（tray.toml、`<id>_tray.py` サンプル（ThreadWorker 版）、requirements.txt、
  README 断片）。既存ファイルは上書きしない。
  requirements.txt の参照タグは実行中の `trayhost.__version__` から `@v{__version__}` として組み立てる。

## テスト

- pytest。実トレイ・実タスク登録・実 kill はしない（schtasks と pystray はモック）。
  ただし Mutex/Event/pidfile/JobObject/find_live は実 OS で小さく確かめてよい（自分で起動した子プロセスのみ対象）。
- 生成 XML のスナップショット的検証（必須要素が入っているか、UTF-16 で書かれるか）。
- stop が PID ファイル無し・create_time 不一致・空 id のときに何も kill しないこと。
- ログ回帰テストでは自然終了する Python 子プロセスの NUL・パイプ・ファイル出力を実際に確認する。
- `--basetemp` にプロジェクト内パスを指定しない。

## v0.3.4 の修正

- 子の停止（TimeoutExpired / AccessDenied 等）、JobObject.close、子と出力スレッドの終了待ちの例外を記録して後始末を継続し、参照・生成時刻を初期化する。
- JobObject.close はツリー停止の成否によらず試行する。監視ループの想定外の例外も error / ExitInfo(reason="error") として記録し、既存のバックオフで再試行する。停止要求時は再起動しない。
