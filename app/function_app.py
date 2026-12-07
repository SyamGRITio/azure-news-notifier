"""Azure Functionsのタイマー起動と依存サービスの構成。"""

import logging
import os
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import azure.functions as func
from azure.identity import ManagedIdentityCredential
from azure.storage.blob import BlobClient

from notifier.core import run
from notifier.http_client import HttpClient, validate_https_url
from notifier.notifications.line import LineNotifier
from notifier.notifications.slack import SlackNotifier
from notifier.settings import load_settings
from notifier.state_store import AlreadyRunningError, BlobStateStore
from notifier.translation import FoundryTranslator

app = func.FunctionApp()
JST = timezone(timedelta(hours=9))
# 20分の強制終了前に、結果通知と保存の時間を残す。
LINE_DEADLINE_SECONDS = 18 * 60 + 20
ARTICLE_FINISH_RESERVE_SECONDS = 45


def run_azure():
    """Azure用の設定・認証・保存先を用意し、配信本体へ渡す。"""
    settings = load_settings()
    started = time.monotonic()
    feeds = settings.feeds

    def seconds_left():
        return settings.run_seconds - (time.monotonic() - started)

    def can_process_articles():
        return seconds_left() > ARTICLE_FINISH_RESERVE_SECONDS

    def can_send_line():
        return time.monotonic() - started < LINE_DEADLINE_SECONDS

    blob_url = os.environ["STATE_BLOB_URL"]
    validate_https_url(blob_url, host_suffix=".blob.core.windows.net")
    parts = urlsplit(blob_url)
    if parts.query or len(parts.path.strip("/").split("/")) < 2:
        raise ValueError("Use a Blob URL without a SAS token")

    # Azure上では開発者のCLI認証へフォールバックせず、Functions自身のIDだけを使います。
    with ManagedIdentityCredential() as credential:
        with BlobClient.from_blob_url(blob_url, credential=credential) as blob:
            store = BlobStateStore(blob)
            with store.locked():
                state = store.load()
                http = HttpClient()
                translator = FoundryTranslator(
                    os.environ["FOUNDRY_ENDPOINT"],
                    settings.deployment,
                    lambda: (
                        credential.get_token("https://cognitiveservices.azure.com/.default").token
                    ),
                    http,
                    reasoning_effort=settings.reasoning_effort,
                    max_completion_tokens=settings.max_completion_tokens,
                    requests_per_minute=settings.requests_per_minute,
                    tokens_per_minute=settings.tokens_per_minute,
                    seconds_left=seconds_left,
                )
                # Key Vault参照はFunctionsが解決済みの値を環境変数から受け取ります。
                slack = SlackNotifier(os.environ["SLACK_WEBHOOK_URL"], http)
                line_token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
                line_recipient = (
                    settings.line_recipient or os.environ.get("LINE_RECIPIENT_ID", "")
                ).strip()
                line = None
                if line_token and line_recipient:
                    line = LineNotifier(
                        line_token, line_recipient, http, daily_limit=settings.line_daily_limit
                    )
                elif line_token or line_recipient:
                    # トークンだけが設定済みでも、既存Slackの配信は止めません。
                    logging.warning("LINE delivery disabled: LINE configuration is incomplete")

                def translate(article):
                    store.ensure_lock()
                    return translator.translate(article)

                def send(digest):
                    # 排他を失った実行が、遅れてSlackへ投稿することを防ぎます。
                    store.ensure_lock()
                    if digest.is_summary:
                        logging.info(
                            "Azure news delivery result: configured_feeds=%s articles=%s "
                            "sent_slack=%s sent_line=%s failed_feeds=%s "
                            "translation_failures=%s delivery_failures=%s "
                            "translation_attempts=%s translation_limit=%s "
                            "translation_limited=%s remaining=%s deferred=%s held_line=%s",
                            digest.total_feeds,
                            len(digest.articles),
                            digest.sent_slack,
                            digest.sent_line,
                            digest.failed_feeds,
                            digest.translation_failures,
                            digest.delivery_failures,
                            digest.translation_attempts,
                            digest.translation_limit,
                            digest.translation_limited,
                            digest.remaining,
                            digest.deferred,
                            digest.held_line,
                        )
                    slack.send(digest)

                def send_line(digest):
                    store.ensure_lock()
                    return line.send_many(
                        digest,
                        state,
                        store.save,
                        has_time=can_send_line,
                    )

                def fetch(url):
                    store.ensure_lock()
                    logging.info(
                        "Azure news feed read: name=%s url=%s", settings.feed_names[url], url
                    )
                    return http.get(url)

                result = run(
                    feeds,
                    fetch,
                    translate,
                    send,
                    state,
                    datetime.now(JST).strftime("%Y-%m"),
                    store.save,
                    send_line_batch=send_line if line is not None else None,
                    monthly_limit=settings.monthly_limit,
                    has_time=can_process_articles,
                    can_send_line=can_send_line,
                    collect_since_last_run=True,
                    lookback_hours=settings.lookback_hours,
                    current_time=lambda: datetime.now(JST),
                )
                logging.info(
                    "Azure news delivery completed: articles=%s failed_feeds=%s "
                    "translation_failures=%s remaining=%s skipped_undated=%s "
                    "translation_attempts=%s translation_limit=%s "
                    "translation_limited=%s deferred=%s",
                    len(result.articles),
                    result.failed_feeds,
                    result.translation_failures,
                    result.remaining,
                    result.skipped_undated,
                    result.translation_attempts,
                    result.translation_limit,
                    result.translation_limited,
                    result.deferred,
                )
                return result


@app.function_name(name="daily_news")
@app.timer_trigger(
    schedule=load_settings().schedule, arg_name="timer", run_on_startup=False, use_monitor=True
)
def daily_news(timer: func.TimerRequest) -> None:
    try:
        run_azure()
    except AlreadyRunningError:
        logging.warning("Azure news delivery skipped: another execution is running")
    except Exception as error:
        # Azure SDKの例外本文にも接続情報が含まれ得るため、型名だけを記録します。
        logging.error("Azure news delivery failed: %s", type(error).__name__)
        raise RuntimeError(
            "Azure news delivery failed; inspect configuration and permissions"
        ) from None
