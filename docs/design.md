# インフラ設計

[README](../README.md) / [構築ガイド](create_guide.md) / [アプリの使い方と内部構成](app.md)

## 構成と責務

![Azure Functionsの配信とLogic Appsによる完了監視](images/architecture.png)

Azure Functionsが記事を配信し、別のLogic Appが完了を確認します。Functionsが起動しなかった場合も、Logic Appが動作していれば完了ログの欠落を検知できます。検索・判定・Slack通知はLogic Appで行います。

## リソース設定

表は構築ガイドの例（`prd`、`location = 'japaneast'`、`region = 'jpe1234'`）です。Key VaultとStorageの末尾 `p7x2` は、BicepがリソースグループIDから生成する4文字の例です。

| リソース | 名前の例 | 設定・用途 |
| --- | --- | --- |
| リソースグループ | `rg-azurenews-prd-jpe1234` | 東日本 |
| Foundry | `aif-azurenews-prd-jpe1234` | アプリが翻訳APIを呼ぶアカウント |
| Foundryプロジェクト | `proj-azurenews-prd-jpe1234` | Foundry内のプロジェクト。アプリはアカウント側のエンドポイントを使用 |
| モデルデプロイ | `translation` | `gpt-5.4-mini` / `2026-03-17` / `DataZoneStandard` / 容量20。現行バージョンの提供終了時に更新 |
| Key Vault | `kv-azurenews-prd-p7x2` | Standard・RBAC。SlackとLINEの接続情報を保持 |
| Storage Account | `stazurenewsprdp7x2` | StorageV2・Standard LRS・匿名公開無効。削除されたBlobとコンテナの保持期間は7日 |
| Functionsプラン | `asp-azurenews-prd-jpe1234` | Flex Consumption（`FC1`）。Always Readyは未設定 |
| Function App | `func-azurenews-prd-jpe1234` | Linux・Python 3.12・512 MB。`daily_news` を08:00と20:00 JSTに実行 |
| Application Insights | `appi-azurenews-prd-jpe1234` | Functionsの実行ログを収集 |
| Log Analytics | `log-azurenews-prd-jpe1234` | ログを30日保持し、KQLで検索 |
| Logic App | `logic-azurenews-prd-jpe1234` | 配信予定の45分後（08:45と20:45 JST）に完了を確認 |
| デプロイ用ID | `id-azurenews-deploy-prd-jpe1234` | GitHub Actionsが使用するユーザー割り当てマネージドID |

ストレージは1アカウント内で、配備パッケージ用の `app-package`、Functionsホスト用の `azure-webjobs-hosts` と `azure-webjobs-secrets`、配信状態用の `notifier-state` に分けています。`state.json` はアプリが作成します。

## 認証と権限

FunctionsとLogic Appはそれぞれ自身のシステム割り当てマネージドIDを使います。Microsoft Entra IDからアクセス先ごとのトークンを取得し、APIに提示します。各サービスは、そのリソースに割り当てられたロールで操作を認可します。

| 誰が使うか | アクセス先とロール | 操作 |
| --- | --- | --- |
| Function App | Storage Accountの `Storage Blob Data Owner` | Functionsホストと配備用のBlob、`state.json` の読み書きと排他 |
| Function App | Foundryアカウントの `Cognitive Services OpenAI User` | 翻訳APIの呼び出し |
| Functionsプラットフォーム | Key Vaultの `Key Vault Secrets User` | Function AppのIDでKey Vault参照を解決。Pythonは解決済みの環境変数を読む |
| Logic App | Log Analyticsワークスペースの `Log Analytics Reader` | 完了ログを検索 |
| Logic App | Key Vaultの `Key Vault Secrets User` | 通知が必要な場合にSlack Webhookを取得 |
| Azureの構築担当者 | Key Vaultの `Key Vault Secrets Officer` | Bicepを実行したユーザーがシークレットを登録・更新 |

GitHub Actionsの配備では、GitHubが発行したOIDCトークンをMicrosoft Entra IDに渡します。AzureはフォークのリポジトリとGitHub Environmentをフェデレーション資格情報に照合します。配備ジョブは専用のユーザー割り当てIDを使い、対象Function Appに付与された `Website Contributor` でアプリを配備します。IDやEnvironmentの設定手順は[構築ガイド](create_guide.md#4-github-actionsを設定して配備する)にあります。

## 完了ログの監視

Logic Appは08:45と20:45 JSTに、Log Analyticsの `AppTraces` をKQLで検索します。

1. `app/settings.json` からBicep経由で渡された配信時刻を使い、直近の配信予定時刻を求めます。
2. その予定時刻から検索時点までを対象に、指定したApplication Insightsの `Azure news delivery completed:` で始まるログを数えます。

| 検索結果 | Slackへの通知 |
| --- | --- |
| 完了ログが1件以上 | 通知なし。新着0件で正常終了した場合も含む |
| 完了ログが0件 | 配信完了を確認できなかったことを通知 |
| 検索に失敗またはタイムアウト | 配信状況が未確認であることを通知 |

通知時だけKey VaultからWebhookを取得し、通知先URLをLogic Appの実行履歴に表示しないよう、シークレット取得と送信の入出力を保護します。Slackへの監視通知は自動再試行しません。

完了ログがあっても個々の記事の配信成功までは確認できません。手動実行の完了ログも集計対象です。ログの取り込みが遅れた場合は警告が出ることがあり、Logic App自体が起動しなければこの仕組みからは通知されません。

費用の実績は[README](../README.md#利用技術と費用)、実行や保存の上限は[料金と保持期間](app.md#料金と保持期間)を参照してください。
