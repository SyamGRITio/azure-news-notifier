# Azure News Notifier

AzureのRSS / Atomを毎日 **08:00・20:00（日本時間）** に確認し、英語のタイトルとRSS概要を日本語にしてSlackへ配信します。LINEは任意で追加できます。記事全文は取得・翻訳しません。

![配信と監視の全体像](docs/images/architecture.png)

[編集元（draw.io）](docs/images/architecture.drawio) · [Azure公式アイコン](https://learn.microsoft.com/ja-jp/azure/architecture/icons/)

RSSはサイトが公開する記事一覧です。アプリから定期的に取得する方式で、サイト側から通知が届く仕組みではありません。

| 知りたいこと | ドキュメント |
|---|---|
| 処理順と、途中で止まった場合の動き | [アプリの仕組み](docs/code-design.md) |
| 設定項目・テスト・ログの確認方法 | [設定・運用マニュアル](docs/app-manual.md) |
| Azureリソース・認証・監視 | [インフラ設計](docs/design.md) |

取得元・配信時刻・上限は `app/settings.json` で変更します。既定の翻訳枠は月300回、LINEは1日最大6送信リクエストです。月50円以内を目標とする小規模構成ですが、費用の固定上限ではありません。

| 配置 | 用途 |
|---|---|
| `app/` | Azureに配置するアプリ |
| `tools/` | ローカル確認ツール |
| `tests/` | 自動テスト。Azureへの配置対象外 |

現時点の対象はdev環境です。インフラのBicep化・prd環境は未対応です。
