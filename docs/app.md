# アプリの使い方と内部構成

[README](../README.md) / [初期構築](create_guide.md) / [インフラ設計](design.md)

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

`function_app.py` がAzure用の認証・依存サービスを組み立て、`core.py` が処理順を決めます。この分割により、自動テストでは取得・翻訳・送信・保存を差し替えて配信ルールを検証できます。通知先ごとの整形・上限制御と、共通のHTTP通信は別モジュールに置いています。

## Python内部構成

矢印は実行時の呼び出し・データの流れを示します。`core.py` からの翻訳・通知・保存・RSS取得は `function_app.py` が渡す関数を経由します。点線の `models.py` は共通データ構造の利用です。

```mermaid
flowchart TB
    subgraph Azure["Azure"]
        subgraph Function["Azure Function App"]
            Timer["Timer Trigger"]
            Platform["Functionsプラットフォーム<br/>Key Vault参照の解決"]
            MI["Function Appの<br/>システム割り当てマネージドID"]
            subgraph App["配備する app/（Python）"]
                Entry["function_app.py<br/>起動・依存サービスの構成"]
                JSON["settings.json"]
                subgraph Notifier["notifier パッケージ"]
                    Config["settings.py<br/>設定読込・検証"]
                    Core["core.py<br/>配信処理の全体制御"]
                    Parser["feed_parser.py<br/>RSS解析"]
                    Translate["translation.py<br/>翻訳処理"]
                    State["state_store.py<br/>状態管理"]
                    Models["models.py<br/>共通データ構造"]
                    subgraph Notify["notifications パッケージ"]
                        Slack["slack.py<br/>個別配信・結果通知"]
                        Line["line.py<br/>まとめ配信・利用枠確認"]
                    end
                    HTTP["http_client.py<br/>共通HTTP通信"]
                end
            end
        end
        Entra["Microsoft Entra ID"]
        KV[("Key Vault<br/>Vaultスコープの Key Vault Secrets User")]
        Blob[("Blob Storage / state.json<br/>アカウントスコープの Storage Blob Data Owner")]
        Foundry["Azure AI Foundry / GPT-5.4 mini<br/>アカウントスコープの Cognitive Services OpenAI User"]
    end
    subgraph External["Azure外部"]
        RSS["RSS / Atom配信元"]
        SlackAPI["Slack"]
        LineAPI["LINE Messaging API"]
    end

    Timer --> Entry
    Entry --> Config --> JSON
    Entry -->|依存サービスを渡す| Core
    Entry -->|ManagedIdentityCredential| MI
    Platform -->|同じIDを使用| MI
    MI <-->|サービスごとのアクセストークン取得| Entra
    Platform <-->|Vault用トークンでシークレット取得| KV
    Platform -->|解決した値を環境変数として提供| Entry
    Entry -->|Blob SDKを構成して状態読込・排他| State
    Core --> Parser
    Core --> Translate
    Core -->|保存| State
    Core --> Slack
    Core --> Line
    Core -.-> Models
    Core -->|RSS取得| HTTP
    Translate --> HTTP
    Slack --> HTTP
    Line --> HTTP
    State <-->|Blob SDKがStorage用トークンで読込・保存・排他| Blob
    HTTP <-->|Foundry用トークンで翻訳APIを呼び出す| Foundry
    HTTP <-->|記事取得| RSS
    HTTP -->|Webhook| SlackAPI
    HTTP <-->|配信・利用枠確認| LineAPI

    classDef main fill:#dbeafe,stroke:#7198c5,color:#1e3a5f
    classDef logic fill:#dcfce7,stroke:#79a78a,color:#14532d
    classDef storage fill:#fef3c7,stroke:#b5a064,color:#78350f
    class Entry,Timer main
    class Core logic
    class Blob,KV storage
```

Microsoft Entra IDはFunction AppのIDに対してアクセス先ごとのトークンを発行します。Blob SDK、FoundryへのHTTPリクエスト、プラットフォームのKey Vault参照は、対応するトークンを提示します。各サービスは図のスコープに割り当てられたRBACロールで操作を認可します。PythonはKey Vault参照の解決結果を環境変数から読み込みます。

GitHub Actionsの配備は別の認証経路です。GitHubが発行したOIDCトークンを使って、配備専用のユーザー割り当てマネージドIDでAzureにログインします。権限はFunction Appスコープの `Website Contributor` です。[設定方法](create_guide.md#4-github-actionsを設定して配備する)

## 1. 通常設定

`app/settings.json` を編集し、テスト後に再デプロイします。通常設定はBlobに登録しません。

| 項目 | 既定値 | 意味 |
|---|---|---|
| `delivery.hours_jst` | `[8, 20]` | 日本時間の配信時刻。分・秒は0 |
| `delivery.monthly_translation_limit` | `300` | 月間の翻訳試行枠。日本時間の月替わりに回数だけリセット |
| `delivery.run_seconds` | `900` | 記事処理の時間予算。設定可能範囲60〜900秒 |
| `delivery.first_run_lookback_hours` | `12` | 初回は実行時刻、以後は前回取得成功時刻からさかのぼる時間 |
| `foundry.deployment` | `translation` | Azure側のモデルデプロイ名。Bicepは `gpt-5.4-mini` を配備 |
| `foundry.capacity` / `requests_per_minute` | `20` / `20` | アプリ内の20,000 TPM / 20 RPM。Azure側の割り当てに合わせる |
| `foundry.reasoning_effort` / `max_completion_tokens` | `none` / `400` | 翻訳要求の推論設定と出力トークン上限 |
| `line.recipient_id` | 空 | LINE送信先ID。空なら環境変数を参照 |
| `line.daily_request_limit` | `6` | 日本時間の1日あたり送信リクエスト上限。最大6 |
| `feeds[].name` / `url` / `enabled` | 登録済み9フィード | 表示名、RSS / AtomのHTTPS URL、有効・無効 |

英語記事が月300件来る保証はありません。上限は利用者の設定で変更できます。翻訳枠は請求上の厳密なAPI要求数とは異なり、受付制限への再試行や通信結果不明を保守的に扱います。

配信時刻を変えたら、アプリの再配備とBicepの再適用を行います。Functionsは配備したJSONからスケジュールを作り、監視用Logic AppはBicepが同じJSONから読み込んだ時刻の45分後に確認します。Foundryのモデル・SKUは `infra/modules/foundry.bicep` が決めます。JSONの `foundry.model` / `sku` は参照情報です。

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

LINEの有効化・停止は[構築ガイドのLINE設定](create_guide.md#3-key-vaultとline設定)を参照してください。送信先を変更する場合、旧宛先向けの送信途中の状態を先に確認してください。

FunctionsのStorage認証設定、Application Insights接続文字列、`AzureWebJobs.daily_news.Disabled`などは基盤・運用設定です。上表にないことを理由に一括削除しないでください。`Disabled=true`のままでは定期配信されません。

Webhook・トークン・実値の`.env`はGitへ登録しません。ローカル確認用の見本は `app/.env.example` です。

## 3. 記事をキューに入れて配信するまで

```mermaid
flowchart TD
    start["08:00 / 20:00 JST に起動"] --> state[("state.json<br/>初回は空の状態を作成し、Blobの排他を取得して読む")]
    state --> rss["有効なRSSから記事を取得・解析"]
    rss --> seen{"配信済みURLか、pending にある？"}
    seen -->|はい| skip["新規登録しない"]
    seen -->|いいえ| date{"記事日時が対象期間内？"}
    date -->|期間外・日時不明| skip
    date -->|期間内| save["記事を state.json の pending に保存"]
    save --> queue["保存済みの pending を新しい記事から処理"]
    state -->|前回の残件も使う| queue
    queue --> decide{"訳文が保存済み？<br/>日本語タイトルか、月間翻訳枠に到達した？"}
    decide -->|はい| reuse["保存済みの訳文または原文を使う"]
    decide -->|すべていいえ| translate["翻訳枠の使用を保存してから Foundry を呼ぶ"]
    translate -->|翻訳成功| translated["訳文を pending に保存"]
    translate -->|翻訳失敗| reuse
    translate -->|受付制限などで持ち越し| hold["記事を pending に残して次回へ"]
    translated --> slack["Slack未送信なら記事ごとに投稿し、成功URLを保存"]
    reuse --> slack
    slack --> line["LINE有効時は未送信分をまとめて送り、成功URLを保存"]
    line --> finish["完了分を pending から除いて state.json を保存<br/>残件は次回へ引き継ぐ"]
```

RSSの取得後、**有効な記事リンクがあり、状態に配信済み・処理中として登録されておらず、記事日時が対象期間内**なら、`state.json` の `pending` に追加します。`state.json` が存在しない初回は空の状態から始め、同じ日時条件で判定します。

さかのぼる時間は `delivery.first_run_lookback_hours`（既定12時間、設定範囲1〜168時間）です。設定名に `first_run` とありますが、2回目以降も使います。

| そのRSSの状態 | 新規記事の対象期間（既定） |
| --- | --- |
| 取得成功の記録がない | 今回の実行時刻の12時間前から今回の実行時刻まで |
| 取得成功の記録がある | そのRSSの前回取得成功時刻の12時間前から今回の実行時刻まで |

たとえば前回が12月12日08:00、今回が同日20:00なら、12月11日20:00からの24時間分を確認します。12時間重ねるのはRSSへの掲載遅れを拾うためです。期間外の記事は遅れて掲載されても拾えない場合があります。RSS取得の回数や通信量が減るとは限りません。

取得に失敗したRSSの成功時刻は進まず、復旧時は対象期間が広がります。`pending` に保存済みの記事には日時条件を再適用しません。RSSを無効にすると、そのRSSの `pending` も処理対象から外します。

## 4. 実行時間と送信単位

記事は直列に処理し、最後にSlackへ実行結果を通知します。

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

## 料金と保持期間

| 対象 | 現在の設定と見直すところ |
| --- | --- |
| 翻訳 | 月300回の試行枠、1記事あたり出力最大400トークンが既定です。枠を使い切ると原文で配信します。翻訳を止めて原文だけ配信するなら `delivery.monthly_translation_limit` を `0` にします。 |
| Functions | 定期実行は1日2回。1回の実行上限は20分です。Flex Consumptionの最大100インスタンスはスケール設定で、月間の実行回数や料金の上限ではありません。この配信処理はBlobの排他で同時実行を防ぎます。 |
| LINE | アプリの送信リクエストは1日最大6回。送信前にLINE公式アカウントの月間枠も確認します。 |
| ログ | BicepのLog Analyticsワークスペース既定の保持期間は30日です。ログ量に応じたAzureの費用は別途確認します。 |
| Blob Storage | BicepはBlobとコンテナの論理削除を7日保持します。使用中のBlobを日数で消すライフサイクルルールは定義していません。 |

Azureの請求額を止める上限は、この構成にはありません。使いすぎに気づくため、Azure Cost Managementで実績や予測に対する通知を設定できます。[Azureの予算とアラート](https://learn.microsoft.com/ja-jp/azure/cost-management/tutorial-acm-create-budgets)

`state.json` は同じBlobに上書きします。Pythonが配信済みURLだけを整理するため、Blob全体を期限で削除する設定は不要です。Storageの料金は保存容量に加えて読み書きにもかかるため、履歴を整理しても操作回数は減りません。

### 翻訳モデルの更新

Bicepはデプロイ名 `translation` に `gpt-5.4-mini` のバージョン `2026-03-17` を指定しています。`OnceCurrentVersionExpired` を選んでいるため、そのバージョンの提供終了時にAzureが既定バージョンへ自動更新します。Pythonはデプロイ名で呼ぶので、配備し直さなくても翻訳結果が変わり得ます。モデル更新後はAzureの実際のバージョンと翻訳結果を確認します。[モデルのバージョン更新](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/working-with-models)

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

## 6. 状態保存と再送

たとえばSlackが成功し、LINEが失敗した記事は、訳文とともに `pending` に残ります。次回は保存した訳文を使い、LINEだけ再試行します。結果不明のLINE送信は同じ再試行キーを使い、23時間以降は対象記事の自動再送を保留します。Slack受付直後の強制終了など、成功記録を保存できなかった場合は重複投稿の可能性があります。

| 条件 | 動作 |
| --- | --- |
| 対象記事0件 | Slackに結果を通知し、LINEには送らない |
| 日本語タイトル・月間翻訳枠に到達 | 原文で配信。翌月の自動再翻訳なし |
| 翻訳の受付制限・時間不足 | 記事を保存し、次回に持ち越す |
| その他の翻訳失敗 | 原文で配信し、Slackの結果に失敗を記録 |
| 一部のRSS取得に失敗 | 他のRSSは続行し、失敗したRSSの確認時刻は維持 |
| LINEの日次・月間枠不足 | LINE分を保存し、Slack配信は続行 |

完了後は記事内容・訳文を待ち行列から除き、宛先ごとの成功時刻とURLを残します。次回以降の実行で、成功から60日経過した履歴を整理します。`pending` の記事は、片方だけ配信に成功していても再開用の履歴を残します。履歴を整理した後に同じURLがRSSに再登場し、日時条件を満たせば再配信されることがあります。

日時を持たない旧履歴は、移行時刻から60日保持します。新形式を旧版は読み込めないため、既存環境を更新する前に `state.json` のバックアップを保管してください。

RSSから消えた未保存の記事は復元できず、API受付は端末での到着や既読を保証しません。

## ログと保存状態の確認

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
| `delivered_urls` / `line_delivered_urls` | Slack / LINEの配信除外URLとUTCの成功時刻。LINE導入時に引き継いだURLも含む |
| `pending` / `feed_cursors` | 作業途中の記事・訳文 / RSS別の前回確認時刻 |
| `line_day` / `line_requests_today` | LINEの日付と送信予約数 |
| `line_month` / `line_month_used` | LINEの月と、API使用量・アプリ予約から保持する使用数 |
| `line_inflight` / `line_uncertain_urls` | 再試行中の送信 / 自動再送を保留した記事URL |

確認のためにBlobを空にしないでください。再送・翻訳枠やLINE日次枠のリセット・未完了記事の消失につながります。状態の破損や排他喪失では、安全のため配信を停止します。
