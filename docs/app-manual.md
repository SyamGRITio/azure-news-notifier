# 設定・運用マニュアル

[README](../README.md) / [アプリの仕組み](code-design.md) / [インフラ設計](design.md)

## ファイルの役割

| ファイル（`app/`配下） | 担当 |
|---|---|
| `function_app.py` | タイマー起動、Azure認証、各処理への接続 |
| `notifier/settings.py` / `settings.json` | 通常設定の読み込み・検証 / 設定値 |
| `notifier/core.py` | 選別・翻訳判断・配信・保存の順序 |
| `notifier/feed_parser.py` | RSS / Atom解析、日時・URL・日本語タイトル判定 |
| `notifier/translation.py` | Foundry呼び出し、待機、応答検証 |
| `notifier/notifications/slack.py` / `line.py` | 通知先ごとの整形・送信 |
| `notifier/state_store.py` | ローカルJSON / Azure Blob保存、Blob排他 |
| `notifier/models.py` | 記事・保存状態・配信結果のデータ項目 |
| `notifier/http_client.py` | HTTP待ち時間・応答サイズ・転送制限 |
| `host.json` / `requirements.txt` | Functionsホスト設定 / Azure実行用ライブラリ |
| `pyproject.toml` / `.funcignore` | 開発・テスト設定 / 配置除外 |

`__init__.py`はパッケージの起点です。`tools/`と`tests/`はアプリの配置外に置きます。

## 1. 通常設定

`app/settings.json` を編集し、テスト後に再デプロイします。通常設定はBlobに登録しません。

| 項目 | 既定値 | 意味 |
|---|---|---|
| `delivery.hours_jst` | `[8, 20]` | 日本時間の配信時刻。分・秒は0 |
| `delivery.monthly_translation_limit` | `300` | 月間の翻訳試行枠。日本時間の月替わりに回数だけリセット |
| `delivery.run_seconds` | `900` | 記事処理の時間予算。設定可能範囲60〜900秒 |
| `delivery.first_run_lookback_hours` | `24` | 初回は実行時刻、以後は前回確認時刻からさかのぼる時間 |
| `foundry.deployment` | `gpt-5-nano` | Azure側のモデルデプロイ名 |
| `foundry.capacity` | `20` | このモデル用の20 RPM / 20,000 TPMに対応。Azure側も合わせる |
| `line.recipient_id` | 空 | LINE送信先ID。空なら環境変数を参照 |
| `line.daily_request_limit` | `6` | 日本時間の1日あたり送信リクエスト上限。最大6 |
| `feeds[].name` / `url` / `enabled` | 登録済み9フィード | 表示名、RSS / AtomのHTTPS URL、有効・無効 |

英語記事が月300件来る保証はありません。上限は利用者の設定で変更できます。翻訳枠は請求上の厳密なAPI要求数とは異なり、受付制限への再試行や通信結果不明を保守的に扱います。

通常のWebページURLではなくRSS / AtomのURLを指定します。興味・キーワード・重要度の自動選別はありません。RSSは1〜50件を有効にでき、記事数の固定上限は設けず、時間で処理を区切ります。

## 2. 接続設定

| Functionsの環境変数 | 用途 |
|---|---|
| `FOUNDRY_ENDPOINT` | Foundryの接続先。APIキーではなくマネージドIDで認証 |
| `SLACK_WEBHOOK_URL` | Slack Incoming Webhook。AzureではKey Vault参照 |
| `STATE_BLOB_URL` | `https://<account>.blob.core.windows.net/notifier-state/state.json`。SASなし |
| `LINE_CHANNEL_ACCESS_TOKEN` | LINEを使う場合のみ。Key Vault参照 |
| `LINE_RECIPIENT_ID` | LINEを使い、`settings.json`の送信先が空の場合 |

LINEはトークンと送信先の両方がある場合に有効です。既存の`FOUNDRY_DEPLOYMENT`・`DELIVERY_START_AT`は現在のコードでは使いません。

FunctionsのStorage認証設定、Application Insights接続文字列、`AzureWebJobs.daily_news.Disabled`などは基盤・運用設定です。上表にないことを理由に一括削除しないでください。`Disabled=true`のままでは定期配信されません。

Webhook・トークン・実値の`.env`はGitへ登録しません。ローカル確認用の見本は `app/.env.example` です。

## 3. 記事の取得期間

![RSSから取り込む記事の判断](images/selection.png)

<details>
<summary>図のソース（Mermaid）</summary>

```mermaid
flowchart TD
    rss["RSS内の記事"] --> done{"配信済み？"}
    done -->|はい| skip["新規登録しない"]
    done -->|いいえ| pending{"保存済み？"}
    pending -->|はい| resume["保存した記事を再開処理へ"]
    pending -->|いいえ| date{"期間内？"}
    date -->|いいえ・日時不明| exclude["取得対象外"]
    date -->|はい| save["pendingへ保存<br/>新しい記事から処理"]
```

</details>

- 初回：実行時刻の24時間前〜実行時刻。
- 2回目以降：そのRSSの前回確認時刻の24時間前〜実行時刻。
- `pending`に保存済みの記事は、この期間を過ぎても再開対象です。
- RSSを無効にすると、そのRSSの`pending`も処理対象から外します。

例：初回が12月1日08:00なら、11月30日08:00より古い未配信記事は新規取得しません。旧版の残件表示だけでは、待ち行列として保存済みとは限りません。月が変わっても古い記事の取得期間は巻き戻りません。

## 4. 実行時間と送信単位

| 境界 | 設定場所 | 動作 |
|---|---|---|
| 記事処理予算900秒・終了余裕45秒 | `settings.json` / `function_app.py` | 開始14分15秒以降、新しい記事処理を開始しない |
| LINE送信開始期限1,100秒 | `function_app.py` | 開始18分20秒以降、新しいLINE送信を開始しない |
| 全体の強制終了20分 | `host.json` | 実行が続いていればFunctionsが停止 |

作業が終われば直ちに終了します。処理中の通信は境界を越える場合があり、毎回15分・20分実行するものではありません。

| 対象 | 単位・上限 |
|---|---|
| 翻訳 | 記事ごと、直列。タイトル120文字・RSS概要300文字、出力上限400トークン |
| Foundryへの間隔 | 20 RPMなら要求数だけで約3.1秒以上。入力・出力予約量によって長くなる |
| Slack | 1記事1投稿。連投間隔1.1秒以上。処理結果は別投稿 |
| LINE | 1リクエスト最大5テキスト、各5,000 UTF-16単位。記事を分断せずまとめる |
| LINEの枠 | 1日最大6リクエスト。6記事・6分割という意味ではない |

LINEは同じ公式アカウント全体の月間上限・使用量をAPIで確認します。他の配信の利用分も含み、アプリだけで枠を独占・保証するものではありません。

## 5. ローカルで確認する

Python 3.12、リポジトリ直下のPowerShellで実行します。

```powershell
python -m venv app/.venv
& ./app/.venv/Scripts/python.exe -m pip install -e './app[dev,azure]'
& ./app/.venv/Scripts/python.exe -B -m pytest -c app/pyproject.toml tests -q -p no:cacheprovider
& ./app/.venv/Scripts/python.exe -B -m ruff check --no-cache --config app/pyproject.toml app tools tests
```

Git Bashでは各行の先頭の `&` を外します。Linux / macOSではPythonのパスを `app/.venv/bin/python` に読み替えます。

| 確認 | コマンド末尾・実行内容 | 分かること |
|---|---|---|
| 自動テスト | 上記pytest | 仮の通信・日時・保存先で、選別・重複・上限・再開の分岐を検証 |
| オフラインデモ | `-B tools/local_check.py` | 外部通信・状態保存なしで処理例を表示 |
| RSS疎通 | `-B tools/local_check.py --check-feeds` | 実RSSの取得・解析。翻訳・通知・状態保存はしない |
| その他の操作 | `-B tools/local_check.py --help` | 実送信を伴う確認コマンドを表示 |

`--live`・`--smoke-test`・`--preview-test`は実接続・実送信を伴います。ローカルの状態ファイルはAzureとは別なので、Azure側の月間枠・送信履歴を共有しません。

## 6. devで確認する

| 順序 | 操作 | 確認する結果 |
|---|---|---|
| 1 | アプリ変更をPush | GitHub Actionsのテストとデプロイが成功 |
| 2 | Functionsの`daily_news`を手動実行 | 対象記事があれば実際に翻訳・配信・状態保存。1件限定ではない |
| 3 | Slack / LINEを確認 | Slackは個別記事、LINEはまとめ配信。結果通知はSlackのみ |
| 4 | 下記ログを確認 | 取得失敗・翻訳失敗・残件と、実行結果を照合 |
| 5 | 必要なら再実行 | 完了済み記事は再送せず、持ち越し分だけ再開 |

0件で終了した実行は、翻訳やLINE送信の成功を証明しません。再実行時に新着・残件があれば、再び配信されるのは正常です。手動実行も翻訳枠・LINE枠を使います。

## 7. ログと保存状態の確認

Log Analyticsの対象ワークスペースで実行します。

```kusto
AppTraces
| where TimeGenerated > ago(1d)
| where Message startswith 'Azure news delivery result:'
| project TimeGenerated, Message
| order by TimeGenerated desc
```

| ログ項目 | 読み方 |
|---|---|
| `configured_feeds` / `failed_feeds` | 登録RSS数 / 取得できなかったRSS数。記事の上限数ではない |
| `sent_slack` / `sent_line` | 今回、API受付を確認できた記事数 |
| `translation_attempts` / `translation_limit` | 今月の翻訳試行枠の使用数 / 上限 |
| `translation_failures` / `translation_limited` | 翻訳失敗件数 / 月間枠到達による原文配信の有無 |
| `remaining` / `held_line` | 保存中の残件 / そのうちLINE結果不明で自動再送を保留した件数 |
| `deferred` | 時間・翻訳受付待ちなどで処理を持ち越したか |

`Azure news article collected:` は取得元と記事URL、`Azure news article sent:` は送信先と記事URLを記録します。LINE結果不明の記事は `Azure news LINE result uncertain:` で確認します。翻訳失敗は原文配信、完了ログだけでは全件成功を証明しません。

`state.json`の主な項目：

| 項目 | 内容 |
|---|---|
| `month` / `translation_attempts` | 翻訳枠の月と使用数 |
| `delivered_urls` / `line_delivered_urls` | Slack / LINEの配信除外URL。LINE導入時に引き継いだURLも含む |
| `pending` / `feed_cursors` | 作業途中の記事・訳文 / RSS別の前回確認時刻 |
| `line_day` / `line_requests_today` | LINEの日付と送信予約数 |
| `line_month` / `line_month_used` | LINEの月と、API使用量・アプリ予約から保持する使用数 |
| `line_inflight` / `line_uncertain_urls` | 再試行中の送信 / 自動再送を保留した記事URL |

確認のためにBlobを空にしないでください。再送・翻訳枠やLINE日次枠のリセット・未完了記事の消失につながります。状態の破損や排他喪失では、安全のため配信を停止します。
