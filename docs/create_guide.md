# 構築ガイド

[README](../README.md) / [構築後の設定・運用](app.md)

自分のAzureにRSS通知アプリを構築します。このガイドでは、PowerShellで東日本に本番環境（`prd`）を1つ作ります。

## 1. 準備

- Git、Azure CLI（2.76以降を推奨）、Bicep CLI。IDの確認例ではGitHub CLI（`gh`）も使います。ローカルテストにはPython 3.12が必要です。
- Azureサブスクリプションと、リソースグループの作成、リソースのデプロイ、RBACロール割り当てができるアカウント。初回は対象サブスクリプションのOwnerが一例です。Foundryの `gpt-5.4-mini` / `DataZoneStandard` を指定リージョンで作成できるクォータも確認します。
- GitHub Actions、Environments、Secretsを設定できるGitHubアカウント。
- Slackアプリ作成・インストール権限のあるワークスペース。Incoming Webhooksを有効にして通知先チャンネルを選び、Webhook URLを控えます。[Slackの手順](https://api.slack.com/messaging/webhooks)
- LINEを使う場合は、LINE公式アカウントでMessaging APIを有効化し、チャネルアクセストークンと宛先IDを用意します。個人宛てなら公式アカウントを友だち追加し、LINE Developersコンソールのチャネル基本設定にある自分のユーザーIDを使えます。[LINEのユーザーID取得手順](https://developers.line.biz/ja/docs/messaging-api/getting-user-ids/)

公開元からソースコードを取得します。

```powershell
git clone https://github.com/SyamGRITio/azure-news-notifier.git
cd azure-news-notifier
```

自分のAzureに配備する場合は、[公開リポジトリ](https://github.com/SyamGRITio/azure-news-notifier) の **Fork** から、自分のアカウントまたは組織にフォークを作ります。OIDCの設定でリポジトリ名を使うため、名前は `azure-news-notifier` のままにします。フォークの所有者名を入力し、手元からのpush先をフォークに切り替えます。

```powershell
$forkOwner = Read-Host 'フォークの所有者名（GitHubのユーザー名または組織名）'
git remote set-url origin "https://github.com/$forkOwner/azure-news-notifier.git"
az login
az account list --query '[].{name:name,id:id}' --output table
$subscriptionId = Read-Host 'デプロイ先サブスクリプションのID'
az account set --subscription $subscriptionId
if ($LASTEXITCODE -ne 0) { throw 'サブスクリプションを選択できませんでした。' }
az bicep version
```

`az bicep version` で、Azure CLIが実際に使うBicepのバージョンを確認します。この手順は `0.49.2` でコンパイルを確認しています。古い場合は、Azure CLIで管理しているBicepを `az bicep upgrade` で更新し、バージョンを再確認します。[Bicepのリリース情報](https://github.com/Azure/bicep/releases/latest)

## 2. Azureリソースを作る

### 2.1 パラメーターファイルを用意する

リポジトリ直下で見本をコピーします。次に、自分のフォークの所有者名・所有者ID・リポジトリIDを表示します。GitHub CLIに未ログインなら、先に `gh auth login` を実行します。

```powershell
Copy-Item infra/parameters/prd.bicepparam.example infra/parameters/prd.bicepparam
gh api "repos/$forkOwner/azure-news-notifier" --jq '{owner: .owner.login, owner_id: .owner.id, repository_id: .id}'
```

コピーした `infra/parameters/prd.bicepparam` を開き、次の3か所を書き換えます。

| 書き換える項目 | 入れる値 | 例 |
| --- | --- | --- |
| `region` | 自分のリソース名の末尾に付ける文字。小文字の英数字で1〜7文字 | `jpe1234` |
| `githubAccount` | 上のコマンドで出た `owner` と `owner_id` を `@` でつないだもの | `example-user@12345678` |
| `githubRepositoryId` | 上のコマンドで出た `repository_id`。数字を引用符で囲む | `987654321` |

編集後の例です。`region` とGitHubの値は自分のものに置き換えます。

```bicep
using '../main.bicep'

param env = 'prd'
param location = 'japaneast'
param region = 'jpe1234'
param useGeneratedSuffix = true
param githubAccount = 'example-user@12345678'
param githubRepositoryId = '987654321'
```

**設置先は `location`** です。`japaneast` は東日本を指します。`region` は名前に使う値で、たとえばFoundryの名前は `aif-azurenews-prd-jpe1234` になります。公開元の `jpe` のままだと名前が重複するため、自分の値を選びます。Key VaultとStorageの末尾は、見本の `useGeneratedSuffix = true` により自動で4文字が付きます。

### 2.2 Azureに配備する

最初のコマンドでリソースグループを作ります。次にwhat-ifを実行し、予定される変更を確認してから、最後の `create` に進みます。ファイル名はリポジトリにある `resauceGroup.bicep` を使います。

```powershell
$regionCode = Read-Host 'prd.bicepparam の region に書いた値'
if ($regionCode -cnotmatch '^[a-z0-9]{1,7}$') { throw '小文字の英数字で1〜7文字を入力してください。' }
$resourceGroup = "rg-azurenews-prd-$regionCode"
az deployment sub create --location japaneast --template-file infra/resauceGroup.bicep --parameters env=prd "region=$regionCode" location=japaneast
az deployment group what-if --resource-group $resourceGroup --parameters infra/parameters/prd.bicepparam
az deployment group create --resource-group $resourceGroup --parameters infra/parameters/prd.bicepparam
```

選んだ名前が別環境で使用中なら、接尾辞を変更し、パラメーターファイルと `$regionCode` の両方を揃えます。Key Vaultは削除後の保持期間中も名前を再利用できないことがあります。

既存環境に再適用する場合は、使ってきたパラメーターファイルを維持してください。`useGeneratedSuffix` の既定値は `false` です。従来の名前で作った環境を `true` に切り替えると、新しいKey VaultとStorageが配備対象になり、既存のシークレットや配信済みの状態は引き継がれません。

ARM what-ifには未評価の `reference(...)` やAzure側の既定値が差分として出ることがあります。`config/appsettings` はアプリ設定全体を置き換えるため、Portalで追加した設定の有無も確認します。[What-ifの制約](https://learn.microsoft.com/ja-jp/azure/azure-resource-manager/bicep/deploy-what-if) / [Functionsの設定更新](https://learn.microsoft.com/ja-jp/azure/azure-functions/functions-infrastructure-as-code)

## 3. Key VaultとLINE設定

Azure Portalで、作成したリソースグループ内のKey Vault（例 `kv-azurenews-prd-p7x2`）の **シークレット** に以下を登録します。Bicepは実行ユーザーに対象Vaultの `Key Vault Secrets Officer` を割り当てます。権限が反映されるまで少し待つ場合があります。

| シークレット名 | 登録する値 | 用途 |
| --- | --- | --- |
| `slack-webhook-url` | Slack Incoming Webhook URL | Functionsの配信とLogic Appの監視通知 |
| `line-channel-access-token` | チャネルアクセストークン | LINEを使用する場合 |
| `line-recipient-id` | 宛先ID | LINEを使用し、設定JSONに宛先を書いていない場合 |

LINEを使わない場合は、Function Appの環境変数から `LINE_CHANNEL_ACCESS_TOKEN` と `LINE_RECIPIENT_ID` を削除し、`app/settings.json` の `line.recipient_id` を空にします。Bicepは両方のKey Vault参照を作るため、シークレットを作らず参照だけ残すと、未解決の参照文字列が渡り、宛先検証で失敗する場合があります。Bicepの再適用後もこの設定を確認してください。

LINEを後から有効化する場合はシークレットを作り、削除していた環境変数に `@Microsoft.KeyVault(SecretUri=https://<vault-name>.vault.azure.net/secrets/<secret-name>/)` を設定します。実値はGitやGitHub ActionsのSecretsに登録せず、Key Vaultで管理します。

## 4. GitHub Actionsを設定して配備する

1. 自分のフォークの `.github/workflows/prd-deploy.yml` で、`Deploy to Azure Functions` ステップの `app-name` を、Azureに作ったFunction Appの実名（例 `func-azurenews-prd-jpe1234`）に変更し、フォークの `main` に反映します。**Settings → Environments** で `prd` を作り、Actionsが無効なら有効化します。
2. 同じEnvironmentのSecretsに以下の値を登録します。

| Secret | 値 |
| --- | --- |
| `AZURE_CLIENT_ID` | Bicepが作ったユーザー割り当てマネージドID（例 `id-azurenews-deploy-prd-jpe1234`）のクライアントID |
| `AZURE_TENANT_ID` | AzureサブスクリプションのテナントID |
| `AZURE_SUBSCRIPTION_ID` | デプロイ先のサブスクリプションID |

Azure側のフェデレーション資格情報は、`repo:OWNER@OWNER_ID/azure-news-notifier@REPO_ID:environment:prd` と照合します。旧形式のsubjectを使うリポジトリでは、GitHubで変更不可のIDを含める設定（immutable subject）に切り替える必要があります。カスタムsubjectを使用している場合も一致を確認してください。[GitHub OIDCリファレンス](https://docs.github.com/en/actions/reference/security/oidc#immutable-subject-claims)

GitHubの **Actions** で、`prd-deploy.yml` のワークフローを選び、`main` を指定して **Run workflow** を実行します。デプロイ先は手順1の `app-name` で決まります。ワークフローはテスト後にアプリを配備し、以後は `main` の `app/**` を更新したときにも起動します。

## 5. 動作確認

1. Actionsの `build` / `deploy` が成功し、Function Appの関数一覧に `daily_news` が表示されることを確認します。必要なKey Vault参照が解決されていることも確認します。
2. 次の定期実行を待ち、Slackの結果通知と[実行ログ](app.md#ログと保存状態の確認)を確認します。手動実行する場合は実際に配信され、翻訳・LINEの枠を消費するため、テスト用の宛先で実施します。
3. 対象記事がある実行で、Slackに個別記事、LINE有効時にまとめ配信、Blobコンテナ `notifier-state` に `state.json` が保存されることを確認します。記事0件の実行では翻訳・LINE配信までは確認できません。

## 6. 構築した環境を削除する

専用のリソースグループの場合は、`az account show` と `az group show --name $resourceGroup` で対象を確認します。必要なら `state.json` をバックアップしてから `az group delete --name $resourceGroup` を実行します。別のターミナルで実行する場合は `$resourceGroup` に対象グループ名を設定してください。グループ内のリソースすべてが削除対象です。不要になったGitHub Environment、Slack Webhook、LINEのトークンも個別に整理します。
