# 構築ガイド

[README](../README.md) / [構築後の設定・運用](app.md)

GitHubの自分のリポジトリから、AzureにRSS通知アプリを構築します。以下は本番用の `prd` を東日本に構築するPowerShell手順です。検証用の `dev` を使う場合は、環境名・パラメーターファイル・GitHub Environment・ワークフローを `dev` に揃えます。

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

## 2. Azureリソースを作る

Azureでは、Foundryのカスタムサブドメインなどが公開元の環境と重複しないよう、リソース名の接尾辞 `region` に小文字の英数字で1〜7文字を指定します。以下では `jpe1234` を例に使います。Azureのリージョンは `location = 'japaneast'` が指定します。[Azureリソースの命名規則](https://learn.microsoft.com/ja-jp/azure/azure-resource-manager/management/resource-name-rules)

新規構築用のサンプルは `useGeneratedSuffix = true` を指定しています。Key VaultとStorageでは `region` の代わりに、リソースグループIDのハッシュから作る4文字を末尾に使います。同じグループで再実行しても変わりません。例は `kv-azurenews-prd-p7x2` と `stazurenewsprdp7x2` です。

リポジトリ直下でサンプルをコピーし、フォークの識別情報を確認します。GitHub CLIに未ログインなら、先に `gh auth login` を実行します。

```powershell
$regionCode = Read-Host 'リソース名の接尾辞（小文字の英数字、1〜7文字）'
if ($regionCode -cnotmatch '^[a-z0-9]{1,7}$') { throw '接尾辞は小文字の英数字で1〜7文字にしてください。' }
Copy-Item infra/parameters/prd.bicepparam.example infra/parameters/prd.bicepparam
gh api "repos/$forkOwner/azure-news-notifier" --jq '{owner: .owner.login, owner_id: .owner.id, repository_id: .id}'
```

コピーした `infra/parameters/prd.bicepparam` の `region` を `$regionCode` に入力した値に変更します。`githubAccount` には `所有者名@所有者ID`、`githubRepositoryId` にはフォークのリポジトリIDを文字列で設定します。この実ファイルはGitの管理対象外です。

最初のコマンドでリソースグループを作ります。次にwhat-ifを実行し、予定される変更を確認してから、最後の `create` に進みます。ファイル名はリポジトリにある `resauceGroup.bicep` を使います。

```powershell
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

GitHubの **Actions** で、`prd-deploy.yml` のワークフローを選び、`main` を指定して **Run workflow** を実行します。表示名に含まれる `-jpe` は初期値のままでも、デプロイ先は手順1の `app-name` で決まります。ワークフローはpytest、アプリのパッケージ化、AzureへのOIDCログイン、Functionsへのリモートビルド・配備を行います。`prd` は `main` の `app/**` 変更時にも起動します。`dev` は手動実行です。

## 5. 動作確認

1. Actionsの `build` / `deploy` が成功し、Function Appの関数一覧に `daily_news` が表示されることを確認します。必要なKey Vault参照が解決されていることも確認します。
2. 次の定期実行を待ち、Slackの結果通知と[実行ログ](app.md#ログと保存状態の確認)を確認します。手動実行する場合は実際に配信され、翻訳・LINEの枠を消費するため、テスト用の宛先で実施します。
3. 対象記事がある実行で、Slackに個別記事、LINE有効時にまとめ配信、Blobコンテナ `notifier-state` に `state.json` が保存されることを確認します。記事0件の実行では翻訳・LINE配信までは確認できません。

## 6. 構築した環境を削除する

専用のリソースグループの場合は、`az account show` と `az group show --name $resourceGroup` で対象を確認します。必要なら `state.json` をバックアップしてから `az group delete --name $resourceGroup` を実行します。別のターミナルで実行する場合は `$resourceGroup` に対象グループ名を設定してください。グループ内のリソースすべてが削除対象です。不要になったGitHub Environment、Slack Webhook、LINEのトークンも個別に整理します。
