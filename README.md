# Azure News Notifier

AzureのRSS / Atomを毎日 **08:00・20:00（日本時間）** に確認し、英語のタイトルとRSS概要を日本語にしてSlackへ配信します。LINEは任意で追加できます。記事全文は取得・翻訳しません。

![配信と監視の全体像](docs/images/architecture.png)

[編集元（draw.io）](docs/images/architecture.drawio) · [Azure公式アイコン](https://learn.microsoft.com/ja-jp/azure/architecture/icons/)

図は初期構成のものです。現在の翻訳モデルと構築方法は下記の利用技術と構築ガイドを参照してください。

RSSはサイトが公開する記事一覧です。アプリから定期的に取得する方式で、サイト側から通知が届く仕組みではありません。

| 知りたいこと | ドキュメント |
|---|---|
| 自分のAzure環境に構築する | [構築ガイド](docs/create_guide.md) |
| RSSや配信時刻を変える、Pythonの内部構成や再送の仕組みを学ぶ | [アプリの使い方と内部構成](docs/app.md) |
| Azureのリソース分割と監視設計を学ぶ | [インフラ設計](docs/design.md)（初期dev構成の設計資料。現行の構築手順は構築ガイドを参照） |

## 配信例

架空の記事の例です。Slackでは記事ごとに投稿し、最後に実行結果を通知します。LINEを有効にすると、記事をまとめて送ります。

> **Azure Functionsに新しい監視機能が追加されました**
>
> 実行状況を確認するための機能がプレビューで提供されます。
>
> https://example.com/azure-update

## 利用技術と費用

Azure Functions（Flex Consumption・Python 3.12）、Blob Storage、Key Vault、Azure AI Foundry（`gpt-5.4-mini`）、Logic Apps、Application Insights / Log Analyticsを使います。Azureの構成はBicep、Pythonのテストと配備はGitHub Actionsで管理します。

運用例では、2026年12月12日時点のAzure費用は **実績5.77円、月末予測24.54円** でした。実績の主な内訳はStorage 2.93円、Foundry Models 2.80円です。Microsoft BuildやIgniteの開催月は、対象記事と翻訳が増えると費用が上振れします。月100円程度は繁忙月の想定で、実績や上限ではありません。[料金を抑える設定](docs/app.md#料金と保持期間)
