# Azure News Notifier

AzureのRSS / Atomを毎日 **08:00・20:00（日本時間）** に確認し、英語のタイトルとRSS概要を日本語にしてSlackへ配信します。LINEは任意で追加できます。記事全文は取得・翻訳しません。

| 知りたいこと | ドキュメント |
|---|---|
| 自分のAzure環境に構築する | [構築ガイド](docs/create_guide.md) |
| RSSや配信時刻を変える、Pythonの内部構成や再送の仕組みを学ぶ | [アプリの使い方と内部構成](docs/app.md) |
| Azureで使うリソースと監視の設計を知る | [インフラ設計](docs/design.md) |

## 配信と監視の全体像

```mermaid
flowchart LR
    RSS["RSS / Atom配信元"]
    Slack["Slack"]
    LINE["LINE（任意）"]

    subgraph Azure["Azure"]
        Functions["Azure Functions<br/>08:00・20:00 JST"]
        Foundry["Azure AI Foundry<br/>GPT-5.4 mini"]
        Blob[("Blob Storage<br/>配信状態")]
        Vault[("Key Vault<br/>通知用シークレット")]
        Logs[("Application Insights<br/>Log Analytics")]
        Monitor["監視用Logic App<br/>08:45・20:45 JST"]
    end

    Functions -->|RSSを取得| RSS
    Functions -->|翻訳| Foundry
    Functions <-->|配信履歴・残件| Blob
    Functions -->|シークレット参照| Vault
    Functions -->|記事ごとに配信| Slack
    Functions -->|まとめて配信| LINE
    Functions -->|実行ログ| Logs
    Monitor -->|完了ログを検索| Logs
    Monitor -->|Webhookを取得| Vault
    Monitor -->|完了を確認できない場合に通知| Slack
```

## 配信例

架空の記事の例です。Slackでは記事ごとに投稿し、最後に実行結果を通知します。LINEを有効にすると、記事をまとめて送ります。

> **Azure Functionsに新しい監視機能が追加されました**
>
> 実行状況を確認するための機能がプレビューで提供されます。
>
> https://example.com/azure-update

## 工夫した点

- **翻訳の使いすぎを抑える** — 対象をタイトルとRSS概要に絞り、月間回数・入力長・出力長に上限を設けています。
- **途中から再開する** — 訳文と宛先ごとの送信成功を保存し、記録済みの処理を繰り返さず続きから配信します。
- **LINEの月間配信枠を節約する** — LINE公式アカウントにはプランごとに月間の配信枠があります。同じ相手に複数の記事を一度に送れば、記事ごとに送るより通数を節約できます。そのため、Slackは記事ごと、LINEはまとめて配信します。LINEの送信前に月間の残り枠とアプリの日次上限を確認し、枠が足りない分は次回へ持ち越します。
- **履歴の増加を抑える** — 完了した記事の配信済みURLを60日で整理します。未完了の記事は再開に必要な記録を保持します。
- **配信が完了しなかったときに知らせる** — 別のLogic Appが完了ログを確認し、見つからなければSlackに通知します。

詳しい解説記事は準備中です。

<!-- 記事の公開後、この位置にリンクを追加します。 -->

## 利用技術と費用

Azure Functions（Flex Consumption・Python 3.12）、Blob Storage、Key Vault、Azure AI Foundry（`gpt-5.4-mini`）、Logic Apps、Application Insights / Log Analyticsを使います。Azureの構成はBicep、Pythonのテストと配備はGitHub Actionsで管理します。

運用例では、2026年12月12日時点のAzure費用は **実績5.77円、月末予測24.54円** でした。実績の主な内訳はStorage 2.93円、Foundry Models 2.80円です。Microsoft BuildやIgniteの開催月は、対象記事と翻訳が増えると費用が上振れします。月100円程度は繁忙月の想定で、実績や上限ではありません。[料金を抑える設定](docs/app.md#料金と保持期間)

![Azureのコスト分析。実績5.77円、月末予測24.54円。](docs/images/azure-cost-dec-2026-public.png)

サブスクリプション名は公開用に伏せています。
