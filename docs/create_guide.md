# 構築ガイド

[README](../README.md) / [構築後の設定・運用](app.md)

GitHubの自分のリポジトリから、AzureにRSS通知アプリを構築します。以下は `prd` / `jpe` / 東日本の例です。検証用に `dev` を使う場合は、コマンドの `prd`、パラメーターファイル、GitHub Environmentを `dev` に揃えます。

## 1. 準備

- Git、Azure CLI（2.76以降を推奨）、Bicep CLI。ローカルテストにはPython 3.12。
- Azureサブスクリプションと、リソースグループの作成、リソースのデプロイ、RBACロール割り当てができるアカウント。初回は対象サブスクリプションのOwnerが一例です。Foundryの `gpt-5.4-mini` / `DataZoneStandard` を指定リージョンで作成できるクォータも確認します。
- GitHub Actions、Environments、Secretsを設定できるGitHubリポジトリ。OIDC定義のリポジトリ名は `azure-news-notifier` 固定です。同名でフォークします。
- Slackアプリ作成・インストール権限のあるワークスペース。Incoming Webhooksを有効にして通知先チャンネルを選び、Webhook URLを控えます。[Slackの手順](https://api.slack.com/messaging/webhooks)
- LINEを使う場合は、LINE公式アカウントでMessaging APIを有効化し、チャネルアクセストークンと宛先IDを用意します。個人宛てなら公式アカウントを友だち追加し、LINE Developersコンソールのチャネル基本設定にある自分のユーザーIDを使えます。[LINEのユーザーID取得手順](https://developers.line.biz/ja/docs/messaging-api/getting-user-ids/)

```powershell
git clone https://github.com/YOUR_GITHUB_OWNER/azure-news-notifier.git
cd azure-news-notifier
az login
az account set --subscription '<subscription-id>'
az bicep version
```

## 2. Azureリソースを作る

1. リポジトリ直下で `Copy-Item infra/parameters/prd.bicepparam.example infra/parameters/prd.bicepparam` を実行し、コピーを編集します。実ファイルはGitの管理対象外です。
2. `githubAccount` に `所有者名@所有者ID`、`githubRepositoryId` にリポジトリIDを指定します。GitHub CLIがあれば `gh api repos/YOUR_GITHUB_OWNER/azure-news-notifier --jq '{owner: .owner.login, owner_id: .owner.id, repository_id: .id}'` で確認できます。
3. コマンドを順に実行し、what-ifの結果を確認してから最後の `create` に進みます。ファイル名はリポジトリにある `resauceGroup.bicep` を使用します。

```powershell
az deployment sub create --location japaneast --template-file infra/resauceGroup.bicep --parameters env=prd region=jpe location=japaneast
az deployment group what-if --resource-group rg-azurenews-prd-jpe --parameters infra/parameters/prd.bicepparam
az deployment group create --resource-group rg-azurenews-prd-jpe --parameters infra/parameters/prd.bicepparam
```

Storage・Key Vault・Foundryなどの名前は固定パターンで生成されます。グローバル名を別環境が使用中なら、そのままでは構築できません。`region` を名前の接尾辞として変更する場合は、リソースグループ名とワークフローのFunction App名の `-jpe` も合わせる必要があります。Azureリージョンは `location` で指定します。

既存環境への再適用では、ARM what-ifが未評価の `reference(...)` やAzure側の既定値を差分に出すことがあります。特に `config/appsettings` はアプリ設定全体を置き換えるため、Portalで追加した設定の有無を確認します。[What-ifの制約](https://learn.microsoft.com/ja-jp/azure/azure-resource-manager/bicep/deploy-what-if) / [Functionsの設定更新](https://learn.microsoft.com/ja-jp/azure/azure-functions/functions-infrastructure-as-code)

## 3. Key VaultとLINE設定

Azure Portalで `kv-azurenews-prd-jpe` の **シークレット** に以下を登録します。Bicepは実行ユーザーに対象Vaultの `Key Vault Secrets Officer` を割り当てます。権限が反映されるまで少し待つ場合があります。

| シークレット名 | 登録する値 | 用途 |
| --- | --- | --- |
| `slack-webhook-url` | Slack Incoming Webhook URL | Functionsの配信とLogic Appの監視通知 |
| `line-channel-access-token` | チャネルアクセストークン | LINEを使用する場合 |
| `line-recipient-id` | 宛先ID | LINEを使用し、設定JSONに宛先を書いていない場合 |

LINEを使わない場合は、Function Appの環境変数から `LINE_CHANNEL_ACCESS_TOKEN` と `LINE_RECIPIENT_ID` を削除し、`app/settings.json` の `line.recipient_id` を空にします。Bicepは両方のKey Vault参照を作るため、シークレットを作らず参照だけ残すと、未解決の参照文字列が渡り、宛先検証で失敗する場合があります。Bicepの再適用後もこの設定を確認してください。

LINEを後から有効化する場合はシークレットを作り、削除していた環境変数に `@Microsoft.KeyVault(SecretUri=https://<vault-name>.vault.azure.net/secrets/<secret-name>/)` を設定します。実値はGitやGitHub ActionsのSecretsに登録せず、Key Vaultで管理します。

## 4. GitHub Actionsを設定して配備する

1. GitHubの **Settings → Environments** で `prd` を作ります。EnvironmentのVariable `DEPLOY_ENV` は `prd` に設定します。Actionsが無効なフォークではワークフローを有効化します。
2. 同じEnvironmentのSecretsに以下の値を登録します。

| Secret | 値 |
| --- | --- |
| `AZURE_CLIENT_ID` | `id-azurenews-deploy-prd-jpe` のクライアントID。プリンシパルIDとは別の値 |
| `AZURE_TENANT_ID` | AzureサブスクリプションのテナントID |
| `AZURE_SUBSCRIPTION_ID` | デプロイ先のサブスクリプションID |

Azure側のフェデレーション資格情報は、`repo:OWNER@OWNER_ID/azure-news-notifier@REPO_ID:environment:prd` と照合します。旧形式のsubjectを使うリポジトリでは、GitHubで変更不可のIDを含める設定（immutable subject）に切り替える必要があります。カスタムsubjectを使用している場合も一致を確認してください。[GitHub OIDCリファレンス](https://docs.github.com/en/actions/reference/security/oidc#immutable-subject-claims)

GitHubの **Actions** で、名前の末尾が `func-azurenews-prd-jpe` のワークフローを選び、`main` を指定して **Run workflow** を実行します。ワークフローはpytest、アプリのパッケージ化、AzureへのOIDCログイン、Functionsへのリモートビルド・配備を行います。`prd` は `main` の `app/**` 変更時にも起動します。`dev` は手動実行です。

## 5. 動作確認

1. Actionsの `build` / `deploy` が成功し、Function Appの関数一覧に `daily_news` が表示されることを確認します。必要なKey Vault参照が解決されていることも確認します。
2. 次の定期実行を待ち、Slackの結果通知と[実行ログ](app.md#ログと保存状態の確認)を確認します。手動実行する場合は実際に配信され、翻訳・LINEの枠を消費するため、テスト用の宛先で実施します。
3. 対象記事がある実行で、Slackに個別記事、LINE有効時にまとめ配信、Blobコンテナ `notifier-state` に `state.json` が保存されることを確認します。記事0件の実行では翻訳・LINE配信までは確認できません。

## 6. 構築した環境を削除する

専用のリソースグループの場合は、対象サブスクリプションとグループを確認し、必要なら `state.json` をバックアップしてから `az group delete --name <削除対象のリソースグループ>` を実行します。グループ内のリソースすべてが削除対象です。Key Vaultは論理削除の保持期間中に名前の再利用が制限される場合があります。不要になったGitHub Environment、Slack Webhook、LINEのトークンも個別に整理します。
