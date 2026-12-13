# trayhost v0.3.6

[![CI](https://github.com/warabin55/trayhost/actions/workflows/ci.yml/badge.svg)](https://github.com/warabin55/trayhost/actions/workflows/ci.yml)
[![Latest Release](https://img.shields.io/github/v/release/warabin55/trayhost)](https://github.com/warabin55/trayhost/releases/latest)
[![License](https://img.shields.io/github/license/warabin55/trayhost)](LICENSE)
![Platform: Windows](https://img.shields.io/badge/platform-Windows%2010%20%2F%2011-0078D6)

**日本語** | [English](README.en.md)

Windows 専用の Python 常駐アプリ基盤です。Python 3.11 以上が必要です。
依存は `pystray`、`Pillow`、`psutil`。設定はプロジェクトルートの `tray.toml` に置きます。
運用コマンドはすべて Python CLI で提供します。

## 固定バージョンで取り込む

各アプリの `requirements.txt` に次を追加します。

```text
trayhost @ git+https://github.com/warabin55/trayhost.git@v0.3.6
```

対象アプリの venv の Python でインストールしてください。

```console
myapp\.venv\Scripts\python.exe -m pip install -r myapp\requirements.txt
```

editable インストールは使用しません。更新時は各アプリでタグを明示的に変更して再インストールします。
Git URL からのインストールには Git とビルド依存 `hatchling` が必要です。
オフラインでは依存をあらかじめ用意し、ビルド依存も導入済みの環境なら
`--no-build-isolation --no-deps` を付けてインストールできます。

## 新しい常駐アプリを作る

1. trayhost を導入済みの Python から雛形を生成します。

   ```console
   python -m trayhost new .\myapp --id myapp --name "私のアプリ"
   ```

2. `myapp\.venv` を作成し、生成された `requirements.txt` をインストールします。
3. `myapp_tray.py` の `work(stop, ctx)` に処理を実装します。待機には `stop.wait(seconds)` を使い、
   通信などのブロックする操作にはタイムアウトを指定してください。
4. `tray.toml` の必要モジュールを更新し、検証・登録します。

   ```console
   myapp\.venv\Scripts\python.exe -m trayhost check --project .\myapp
   myapp\.venv\Scripts\python.exe -m trayhost install --project .\myapp --start
   ```

`new` は `tray.toml`、`<id>_tray.py`、`requirements.txt`、`README.md` を作ります。
いずれかが既存なら上書きせずエラーになります。ハイフン入り ID も script 起動で利用できます。

## Python API の使用例

```python
from pathlib import Path
from trayhost import TrayApp, ThreadWorker, Color
from trayhost.config import load

def work(stop, ctx):
    ctx.set_state("running")
    while not stop.wait(1):
        # 定期処理
        pass

if __name__ == "__main__":
    app = TrayApp(load(Path(__file__).resolve().parent),
                  states={"running": Color.OK, "bypass": Color.IDLE,
                          "retry": Color.WARN, "error": Color.ERROR},
                  initial_state="retry")
    bypass = {"enabled": False}
    def toggle():
        bypass["enabled"] = not bypass["enabled"]
        app.set_state("bypass" if bypass["enabled"] else "running")
    app.add_menu("バイパス", toggle, checked=lambda: bypass["enabled"])
    app.add_separator()
    raise SystemExit(app.run(ThreadWorker(work)))
```

`TrayApp.run(worker=None)` はメインスレッドで呼びます。戻り値は通常 0 で、二重起動時も 0 です。
末尾に「ログを開く」「ログフォルダを開く」「終了」が付きます。
`add_menu(text, action, checked=None, default=False, enabled=True)` の action は引数なしで、
専用ディスパッチスレッドで実行されます。text / checked / enabled の callable も引数なしです。
これらの表示用 callable は短時間で完了させ、ワーカーと共有する状態は必要に応じてロックしてください。

`set_state(name, detail="")` は状態・詳細が変わったときだけ表示を更新します。
`notify(message, key=None)` は同じ key の通知を状態変更まで抑制し、`clear_notify(key)` で解除できます。
状態は `states` に定義してください。ワーカーの障害用に `error`、子プロセスの稼働用に `running` が必要です。

色は標準パレット `Color.OK=(46,204,113)`（正常）、`Color.WARN=(241,196,15)`（起動・再試行）、
`Color.ERROR=(231,76,60)`（異常）、`Color.IDLE=(149,165,166)`（停止・バイパス）、
`Color.INFO=(52,152,219)`（補助状態）を使います。上の例は既定の states と同じです。
独自色は各値が 0–255 の int の RGB/RGBA タプルで指定できます。色名文字列は ValueError になります。
`new` の雛形もこの既定パレットを使います。

外部サーバーは `ChildSupervisor` で管理できます。

```python
from trayhost import ChildSupervisor
from trayhost.health import http_ok

worker = ChildSupervisor(
    argv=[str(config.python.with_name("python.exe")), "-m", "my_server"],
    cwd=config.project_dir, env={"PORT": "8001"},
    log_path=config.log_dir / "server.log",
    health=lambda: http_ok("http://127.0.0.1:8001/health"), grace=120)
app.add_menu("サーバー再起動", worker.restart)
app.run(worker)
```

`env=None` は親環境を継承し、辞書は親環境に上書きします。stdout と stderr は同じ UTF-8 ログに流れます。
ヘルスチェックは10秒ごと、既定120秒の猶予後に連続3回失敗すると再起動します。
`restart()` と `stop()` は要求をキュー相当のイベントに伝え、`join(timeout)` で終了を待てます。
停止時は生成時刻を確認してツリーを terminate、3秒後に残存プロセスを kill し、子専用 Job を閉じます。

ワーカーの例外・子プロセス終了時は5、10、30、60秒で再起動し、60秒以上の稼働後の障害では5秒に戻ります。
ThreadWorker の target が正常に return した場合は再実行しません。
アプリ終了時にワーカーが10秒以内に止まらない場合だけ、ログを残して `os._exit(1)` を呼びます。

## v0.2 で追加した機能

- **複数ワーカー**: `app.run(w1, w2, ...)` または `app.run([w1, w2])`。実行中の追加・削除は `app.add_worker(w)` / `app.remove_worker(w)`（監視対象を GUI から増減するアプリ向け）。
- **既定の状態名**: `TrayApp(states=...)` は `DEFAULT_STATES`（running / starting / retry / error / stopped / bypass / external）に上書きマージされる。ChildSupervisor が報告する状態名はすべて既定で定義済み。
- **通知**: `notify(message, key=None, title=None)` は表示できたかを bool で返す（失敗時にアプリ側で Tk ポップアップへ切り替えるなど）。同じ key の通知は「状態名」が変わるまで再表示しない（detail だけの変化では再表示しない）。
- **`TrayApp(job_self=True)`**: 自プロセスを KILL_ON_JOB_CLOSE の Job に入れる。Playwright のブラウザなど、アプリが直接起動したものもクラッシュ時に道連れにする。
- **`TrayApp(stop_timeout=秒)`**: 終了時にワーカー停止を待つ上限（既定 10 秒、全ワーカー合計）。
- **ChildSupervisor**:
  - `argv` / `env` に callable を渡すと起動のたびに評価（更新された Cookie などを渡す）。
  - `report=callable(state, detail)` で状態の表示をアプリ側で決められる（既定は ctx.set_state）。`health` 指定時は合格するまで `starting`、合格で `running`。
  - `on_line=callable(line) -> str | None`: 子の出力 1 行ごとに呼ばれ、戻り値をログに書く（None で捨てる）。秘匿情報のマスクやイベント検出に使う。
  - `stale_seconds=N`: N 秒出力が無ければ再起動。
  - `pause()` / `resume()` / `paused`: 子を止めて待機・再開（メニューの「停止/開始」）。
  - `external=callable`: True の間は子を起動せず `external` を報告（`trayhost.health.port_in_use(port)` と組み合わせ、既に別のサーバーが動いていれば監視だけにする）。
  - `log_max_bytes` / `log_backups` / `name`。
- **`trayhost.health.port_in_use(port)` / `wait_for_network(stop)`**。
- **tray.toml `[task] wake_to_run = true`**: スリープからの復帰でタスクを起動させる。

## v0.3 で追加した機能

既存の呼び方（2 引数の `report`、`ThreadWorker(target)`、`remove_worker(w)`）はそのまま動きます。

- **終了理由の構造化（`trayhost.ExitInfo`）**: `report` が `info` 引数（または `**kwargs`）を受け取れる場合だけ、
  `"error"` の報告に `info=ExitInfo(reason, returncode, uptime, detail)` を付けて呼ぶ（それ以外の状態では `info=None`）。
  `reason` は ChildSupervisor が `exit`（子が終了、`returncode` あり）/ `stale`（出力停止）/ `health`（ヘルスチェック3連続失敗）/
  `spawn_error`（起動失敗、`uptime=0`）/ `error`（その他の想定外例外）、ThreadWorker が `exception`。
  直近の値は `worker.last_exit` でも読める。detail の文字列で判定する必要はない。

  ```python
  def report(state, detail, info=None):
      if info and info.reason == "stale":
          app.notify("出力が止まったので再起動しました", key="stale")
      app.set_state(state, detail)
  ```

- **`app.remove_worker(w, wait=False)`**: 停止を指示するだけで join せずに戻る（Tk スレッドなど GUI から呼べる）。
  そのワーカーもアプリ終了時には `stop_timeout` の範囲で join し、止まらなければ従来どおり `os._exit(1)`。
- **`ThreadWorker(target, report=...)`**: target の例外時に `ctx.set_state("error")` を直接呼ばず、ChildSupervisor と同じ形の
  `report(state, detail[, info])` を呼ぶ。アプリ側の状態集計を経由できる。report フック自体の例外はログに残してワーカーは継続。
- **CLI の出力は UTF-8**: `python -m trayhost ...` は stdout / stderr を UTF-8（errors=replace）に切り替える。
  cp932 のパイプへの出力で文字化けしない。`check` の検証用 Python も `PYTHONUTF8=1` で起動する。
- **`TrayApp(cfg, on_start=migrate)`**: 単一起動の判定と PID ファイル書き込みの後、ワーカー起動・トレイ表示の前に
  `migrate(app)` を1回呼ぶ。例外を出すとワーカーを起動せず `run()` が 1 を返す。既に起動中のときは呼ばない。
  （平文 Cookie の移行など、起動のたびに先に1回だけ必要な処理向け）
- **`stop_event=`**: `ThreadWorker(fn, stop_event=ev)` / `ChildSupervisor(..., stop_event=ev)` で既存の
  `threading.Event` を停止フラグとして共有する。外から `ev.set()` しても待機中・バックオフ中のワーカーが 0.5 秒以内に止まる。

  ```python
  stop = threading.Event()
  monitor.stop_event = stop          # アプリ側のコードと共有
  app.run(ThreadWorker(monitor.loop, report=report, stop_event=stop))
  ```

## v0.3.2 の修正

`new` の雛形 `requirements.txt` が実行中のバージョンを指すよう修正しました。

## v0.3.3 の修正

CLI の `start` / `restart` で起動した場合も、`print()` / stderr が `logs/<id>.log` に入るよう修正しました。
`logs.setup()` は None・書き込み不能・NUL の出力先をログ用ライターに差し替えます。
コンソール、パイプ、ファイルへの出力と、StringIO など書き込み可能なオブジェクトは保持します。
既存アプリは `requirements.txt` のタグを `v0.3.3` に上げて再インストールすれば反映されます。

## v0.3.4 の修正

子プロセスの停止がタイムアウトしても監視スレッドが終了せず、バックオフ後に再起動を続けるよう修正しました。
停止・JobObject のクローズ・終了待ちの例外はログに記録し、残りの後始末と状態初期化を続けます。
監視ループの想定外の例外も error として記録し、停止要求がなければバックオフ後に監視を再開します。

## v0.3.6 の変更

- `tray.toml` の `[app] icon = "assets/icon.ico"`（任意）でトレイにアプリ画像を表示し、右下に状態色のバッジを重ねるようにしました。`AppConfig.icon` で参照できます。省略時・読込失敗時は従来の letter 丸アイコンです。

## v0.3.5 の変更

- `trayhost new` が生成する `requirements.txt` の参照先を GitHub リポジトリ URL（`git+https://github.com/warabin55/trayhost.git@v0.3.5`）へ変更しました。
- パブリック公開向けに `pyproject.toml` メタデータ・ドキュメント・GitHub Actions（CI / 自動リリース）を整備しました。

## 既存アプリを移行する

1. 既存のタスクと常駐アプリを、そのアプリ固有の安全な停止・削除手順で停止します。
   trayhost は旧プロセスをコマンドライン検索して停止しません。
2. 固定バージョンの依存と `tray.toml` を追加します。ID は同じログオンセッション内で一意にしてください。
3. 独自のトレイ・Mutex・PIDファイル・停止フラグ・再起動ループを TrayApp に置き換えます。
   Python 内の処理は ThreadWorker、外部プロセスは ChildSupervisor を使います。
4. Tk を使う場合、Tk オブジェクトの生成・操作・破棄を `TkThread.call` の中へ移します。
5. `check` を実行し、`install --start` で現在ユーザーのタスクを登録します。

ポートによる二重起動判定、コマンドライン部分一致 kill、PowerShell 運用スクリプトは不要です。
子は suspended 状態で起動して Job に割り当ててから再開するので、ランチャーの孫も Job に所属します。
トレイは5秒ごとの NIM_ADD 再送で復旧し、トレイループ異常時も5秒後に再作成します。

## tray.toml

```toml
[app]
id = "myapp"                         # 必須。[a-z0-9_-]+
name = "私のアプリ"                    # 省略時 id
letter = "M"                          # 1文字。省略時 name の先頭
icon = "assets/icon.ico"              # 任意。トレイにアプリ画像＋右下に状態色バッジを表示（省略時は letter の丸）

[run]
python = ".venv/Scripts/pythonw.exe"   # 相対または絶対パス
module = "myapp"                      # script とどちらか一方
# script = "myapp_tray.py"             # 相対または絶対パス
args = ["tray"]
required_modules = ["trayhost", "pystray", "PIL", "psutil"]

[task]
name = "私のアプリ"                    # 省略時 app.name
watchdog_minutes = 5                   # 0 で反復無効。既定5
```

相対パスはすべて `tray.toml` のあるディレクトリ基準です。
ログは `logs/<id>.log`（1MiB × バックアップ3個）、PID 記録は `logs/<id>.pid` です。
子ログは既定5MiB × バックアップ1個。改行のない巨大出力は64Ki文字単位で分割してメモリ増大を防ぎます。
一行がサイズ上限を超える場合、その一行ぶんは上限を超えることがあります。

## CLI

```console
python -m trayhost <command> --project .\myapp
```

`--project` は省略時カレントディレクトリです。日本語や空白を含むパスも使えます。
成功は終了コード0、失敗は1です。

| コマンド | 動作 |
| --- | --- |
| `check` | 設定、Python の存在、隣の python.exe で required_modules の実 import を確認 |
| `install [--start]` | check 後、UTF-16 XML でタスク登録。--start で直後に起動 |
| `uninstall` | stop 後、登録済みタスクだけ削除 |
| `start` | PID 記録で生存確認し、未起動なら指定 Python を切り離して起動 |
| `stop [--timeout 15]` | PID+生成時刻確認、名前付きイベント、待機、本人再確認後のツリー停止 |
| `restart [--timeout 15]` | stop → start |
| `status` | PID・起動時刻、タスク登録有無、ログ末尾10行 |
| `new <dir> --id ID --name NAME` | 雛形生成（上書き禁止） |

タスクは現在ユーザーのログオン時に開始します。ウォッチドッグは XML 生成時のローカル時刻を開始時刻とする
別の時刻トリガーで指定分ごとに無期限反復するため、インストール直後から次のログオンを待たずに動作します。
`watchdog_minutes = 0` では時刻トリガーと反復を無効にします。
既存アプリは v0.3.1 への更新後、`python -m trayhost install` を再実行して新しいトリガーを登録してください。
InteractiveToken / LeastPrivilege、重複実行 IgnoreNew、実行時間無制限、バッテリー時も実行、
開始可能時に開始、失敗時は1分間隔で999回再試行します。Python と作業ディレクトリは絶対パスで登録します。
停止対象が未確認なら何も終了しません。PID ファイルの欠落をプロセス検索で補いません。

## 単体で使える API

| モジュール | 公開 API |
| --- | --- |
| `trayhost` | `__version__`, `TrayApp`, `Color`, `ThreadWorker`, `ChildSupervisor`, `WorkerContext`, `AppConfig` |
| `trayhost.config` | `load(project_dir) -> AppConfig`。検証エラーは ValueError |
| `trayhost.win32` | `SingleInstance(app_id)`, `AlreadyRunning`, `StopEvent(app_id)`, `signal_stop(app_id)`, `JobObject()` |
| `trayhost.pidfile` | `PidRecord`, `write(path, app_id=None)`, `read(path)`, `find_live(path)`, `remove_if_own(path)` |
| `trayhost.logs` | `setup(app_id, log_dir, level=INFO)`, `RotatingFileWriter(path, max_bytes=5*1024*1024, backups=1)` |
| `trayhost.health` | `http_ok(url, timeout=3)` |
| `trayhost.tk` | `TkThread()`、`call(fn) -> Future`、`stop()`、`join(timeout)` |

`AppConfig` の主な属性は `project_dir, id, name, letter, python, module, script, args,
required_modules, task_name, watchdog_minutes`。`log_dir, log_path, pid_path, arguments, command` も参照できます。
`WorkerContext` は `set_state(name, detail="")` と `notify(message, key=None)` を提供します。

Mutex / StopEvent / JobObject はコンテキストマネージャとして使い、`close()` も可能です。
StopEvent 所有側は `wait_thread(callback)`、外部側は `signal_stop` を使います。
`signal_stop` はイベントが存在しなければ False を返します。所有側は新しい起動時にイベントをリセットします。
JobObject は `spawn(args, **popen_kwargs)` と `assign_current_process()` を提供します。
後者で自分を割り当てた Job を閉じると自プロセスも終了対象になるので、通常は子専用 Job を使用してください。
`pidfile.write` の app_id 省略時はファイル名の stem を使います。

TkThread は `fn(root)` を200msごとのキュー処理で専用スレッド上に実行します。
通常は1つの root を使い続け、mainloop が quit したら同じ root で再開します。
root 自体が破棄された場合のみ、同じ専用スレッド上で再作成します。
Tk オブジェクトを Future の結果として他スレッドへ持ち出さないでください。
アプリ側で TkThread の stop / join を行ってください。

## 開発・検証

```console
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m hatchling build
```

テストでは実トレイ・タスク登録・kill を禁止し、モックで検証します。
ログの回帰テストだけは、自然終了する Python 子プロセスで NUL・パイプ・ファイル出力を確認します。
Mutex、Event、自己プロセスの PID 記録だけは実 OS で確認します。
一時ファイルは OS の一時ディレクトリを使用し、プロジェクト内を `--basetemp` に指定しません。

## ライセンス

[MIT License](LICENSE)
