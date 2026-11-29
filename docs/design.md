# インフラ設計

[README](../README.md) / [アプリの仕組み](code-design.md) / [設定・運用マニュアル](app-manual.md)

## 構成と責務

![Azureリソースと通信](images/physical.png)

<details>
<summary>図のソース（Mermaid）</summary>

```mermaid
flowchart TD
    rss["公開RSS / Atom"] --> func["Azure Functions・Flex従量課金<br/>08:00・20:00 JST"]
    func --> foundry["Foundry / gpt-5-nano"]
    func <--> storage["Storage / Blob<br/>配信状態・排他"]
    vault["Key Vault<br/>Webhook・LINEトークン"] -->|アプリ設定の参照| func
    func --> slack["Slack"]
    func --> line["LINE・任意"]
    func --> appi["Application Insights"]
    appi --> logs["Log Analytics"]
    logic["Logic Apps・従量課金<br/>08:45・20:45 JST"] -->|完了ログを検索| logs
    logic -->|異常時だけシークレット取得| vault
    logic -->|異常時だけ通知| slack
    github["GitHub Actions<br/>OIDC・デプロイ専用ID"] -->|配置| func
```

</details>

Functionsは配信、Logic Appsは外部からの完了確認を担当します。監視用アラートルール・アクショングループを追加せず、検索・判定・通知をLogic Appsにまとめる構成です。Logic Apps自体が停止した場合の独立した監視は含みません。

## リソース設定

名前は例です。`dev`は環境、`jpe`はJapan Eastです。Storage・Key Vaultなどは利用者ごとに一意の名前にします。

| リソース | 名前の例 | 設定・用途 |
|---|---|---|
| Resource Group | `rg-azurenews-dev-jpe-001` | Japan East |
| Foundry | `aif-azurenews-dev-jpe-001` | gpt-5-nano / Global Standard / 20,000 TPM・20 RPM |
| Foundryプロジェクト | `prj-azurenews-dev-001` | プロジェクト管理。モデル直接呼び出しに必須ではない |
| モデルデプロイ | `gpt-5-nano` | バージョン例2025-08-07、DefaultV2、有効期限到達時に更新 |
| Key Vault | `kv-azurenews-dev-jpe-001` | Standard・RBAC。`slack-webhook-url`・`line-channel-access-token` |
| Storage | `stazurenewsdevjpe001` | StorageV2・Standard LRS・匿名公開無効・TLS1.2以上 |
| 状態コンテナー | `notifier-state` | 非公開。`state.json`はアプリが作成 |
| Functionsプラン | 環境ごとに指定 | Flex従量課金・Always Ready 0 |
| Function App | `func-azurenews-dev-jpe-001` | Linux / Python3.12 / 512MB / システム割り当てID |
| Timer | `daily_news` | `0 0 11,23 * * *`：UTC11・23時＝JST20・08時 |
| Application Insights | `appi-azurenews-dev-jpe-001` | アプリログ・実行時間を記録 |
| Log Analytics | `log-azurenews-dev-jpe-001` | ログ保存・KQL検索 |
| デプロイ用ID | `id-azurenews-deploy-dev-jpe-001` | ユーザー割り当てID・GitHub Actions OIDC |
| Logic Apps | `logic-azurenews-dev-jpe-001` | 従量課金・ステートフル・システム割り当てID |

Functionsホスト・配置パッケージ・配信状態は同じストレージアカウント内で用途を分けます。RSS登録はアプリ同梱の`settings.json`に置き、Blobには置きません。

## 認証の境界

| 実行主体 | 対象・権限 |
|---|---|
| Functionsのシステム割り当てID | モデル呼び出し、Key Vaultシークレット取得、Blobの読み書き・lease |
| デプロイ用ユーザー割り当てID | 対象Function Appへのデプロイ。アプリ実行用IDとは分離 |
| Logic Appsのシステム割り当てID | 対象ワークスペースのログ検索、Slack用シークレット取得 |
| 開発者のローカル確認 | Azure CLIなど本人の資格情報。Azure実行時には使わない |

モデル直接呼び出しでは対象Foundryの`Cognitive Services OpenAI User`、シークレット取得では`Key Vault Secrets User`を使用します。Logic Appsのログ検索には対象ワークスペースの`Log Analytics Reader`を使用します。Functionsホスト・デプロイ用Storageの権限は、アプリ状態Blobの権限とは別に確認します。

GitHubの`dev` Environmentに次を設定します。

| 種類 | 名前 | 用途 |
|---|---|---|
| Secrets | `AZURE_CLIENT_ID` | デプロイ用ユーザー割り当てIDのクライアントID |
| Secrets | `AZURE_TENANT_ID` | AzureのテナントID |
| Secrets | `AZURE_SUBSCRIPTION_ID` | 配置先サブスクリプションID |
| Variables | `DEPLOY_ENV` | `dev`など、配置先名に使う環境名 |

フェデレーション資格情報は対象リポジトリとEnvironmentに限定します。現在のワークフローはfeatureブランチからdevへ配置します。main取り込み・prd追加時には起動ブランチと環境の対応を見直します。実値を公開YAMLに固定しません。

## 完了ログの監視

```text
08:00 配信 → 08:45 朝の完了ログを検索
20:00 配信 → 20:45 夜の完了ログを検索
```

Recurrenceは`Day / interval 1 / Tokyo Standard Time / hours [8,20] / minutes [45]`です。検索HTTPはPOST、本文は次の形式です。

```json
{
  "query": "let expected = bin_at(now(), 12h, datetime(2026-01-01T23:00:00Z)); AppTraces | where TimeGenerated between (expected .. now()) | where _ResourceId endswith '/components/<APPLICATION_INSIGHTS_NAME>' | where Message startswith 'Azure news delivery completed:' | summarize Completed=count()",
  "timespan": "P1D"
}
```

`<APPLICATION_INSIGHTS_NAME>`を対象リソース名に置き換えます。`bin_at`は直近のJST08:00・20:00を求める基準合わせで、基準日時にワークフローを起動する設定ではありません。

- URI：`https://api.loganalytics.azure.com/v1/workspaces/<WORKSPACE_ID>/query`
- マネージドID認証のAudience：`https://api.loganalytics.io`
- ワークスペース名ではなく、ワークスペースIDを指定します。

| 検索結果 | Slack通知 |
|---|---|
| 成功・`Completed`が1以上 | なし。記事0件の正常終了も含む |
| 成功・`Completed`が0 | `⚠️【Azure Functions】配信完了を確認できませんでした。` |
| 検索失敗・タイムアウト | `⚠️【Logic Apps】ログ検索に失敗しました。配信状況は未確認です。` |

検索失敗・タイムアウト後も判定へ進むよう、Composeの実行条件を設定します。通知が必要な場合だけKey VaultからWebhookを取得し、HTTPのSecure inputs / outputsを有効にします。監視通知の送信HTTPは再試行なしです。

完了ログは全件成功の証明ではありません。手動実行も検索に含まれ、ログ遅延で誤警告が起きる場合があります。Logic Apps・Key Vault・Slack自体の障害では通知できません。応答の`Completed`欠落は現在の式では0扱いです。

## コストと再現範囲

月50円以内は目標です。翻訳の入力・出力トークン、Functionsの実行時間、Storage操作、ログ、Key Vault、Logic Apps、LINEの利用量で変わります。翻訳月300回は金額の固定上限ではありません。

Always Readyは0、監視検索は1日2回とし、記事本文や検索用データベースは保持しません。StorageにはFunctions基盤のアクセスもあるため、アプリの実行回数だけで操作料金を見積もらないでください。費用はCost Managementの実績と契約価格で確認します。

現時点ではPortalで構築したdev環境が対象です。Bicepによるリソース作成・権限設定・監視構築と、prd環境は今後の対応範囲です。

## 参考資料（日本語）

- [Flex従量課金](https://learn.microsoft.com/ja-jp/azure/azure-functions/flex-consumption-plan)
- [Key Vault参照](https://learn.microsoft.com/ja-jp/azure/app-service/app-service-key-vault-references)
- [Logic AppsのマネージドID認証](https://learn.microsoft.com/ja-jp/azure/logic-apps/authenticate-with-managed-identity)
- [Recurrenceの設定](https://learn.microsoft.com/ja-jp/azure/connectors/connectors-native-recurrence)
- [Log Analytics APIの認証](https://learn.microsoft.com/ja-jp/azure/azure-monitor/logs/api/access-api)
- [KQLのbin_at](https://learn.microsoft.com/ja-jp/kusto/query/bin-at-function)
