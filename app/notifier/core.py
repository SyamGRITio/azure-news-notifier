"""RSS収集→翻訳→宛先別送信。時間切れでは未送信だけを保存して再開する。"""

import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta, timezone

from .feed_parser import has_japanese, parse_feed, parse_timestamp
from .models import Article, DeliveryState, Digest, PendingArticle
from .translation import TranslationDeferred

FetchFeed = Callable[[str], bytes]
TranslateArticle = Callable[[Article], Article]
SendDigest = Callable[[Digest], None]
SaveState = Callable[[DeliveryState], None]
JST = timezone(timedelta(hours=9))
SUCCESS_HISTORY_RETENTION = timedelta(days=60)


def _collect(
    feeds, fetch, state, save, now, start_at, incremental, lookback_hours, notices, has_time
):
    """取得成功したRSSだけ確認時刻を進める。送信前に未送信記事を保存する。"""
    failed = undated = 0
    known = state.delivered_urls
    if state.line_delivered_urls is not None:
        known = known & state.line_delivered_urls
    for index, source in enumerate(feeds, 1):
        if not has_time():
            notices.append("RSS確認は残り時間不足のため次回へ引き継ぎます。")
            return failed, undated, True
        try:
            entries = parse_feed(fetch(source))
        except Exception:
            failed += 1
            notices.append(f"RSS取得失敗: feed-{index}")
            continue
        cutoff = start_at
        if incremental:
            # 初回・旧版からの切替で過去分を大量再送しない。確認時刻に重複期間を設ける。
            cursor = (
                parse_timestamp(state.feed_cursors[source]) if source in state.feed_cursors else now
            )
            cutoff = cursor - timedelta(hours=lookback_hours)
            if start_at:
                cutoff = max(cutoff, start_at)
        for article in entries:
            if article.url in known or article.url in state.pending:
                continue
            if cutoff is not None:
                if article.published_at is None:
                    undated += 1
                    continue
                if not cutoff <= article.published_at <= now:
                    continue
            state.pending[article.url] = PendingArticle(article, source)
            logging.info(
                "Azure news article collected: source=%s url=%s published=%s",
                source,
                article.url,
                article.published_at,
            )
        if incremental:
            state.feed_cursors[source] = now.isoformat()
        save(state)
    return failed, undated, False


def _prepare(item, translate, state, save, monthly_limit):
    """翻訳回数はAPIの前、結果は送信の前に保存。次回は同じ翻訳を再利用する。"""
    if item.translated is not None:
        return item.translated, item.translation_status
    article = item.article
    status = None
    if has_japanese(article.title):
        translated = article
    elif state.translation_attempts >= monthly_limit:
        translated, status = article, "limited"
    else:
        state.translation_attempts += 1
        save(state)
        try:
            translated = translate(article)
            if not isinstance(translated, Article) or translated.url != article.url:
                raise ValueError("Translator changed article identity")
        except TranslationDeferred as error:
            # HTTPを一度も送っていない場合だけ予約を返す。不明な通信失敗は戻さない。
            if not error.request_sent:
                state.translation_attempts -= 1
                save(state)
            raise
        except Exception:
            translated, status = article, "failed"
    item.translated, item.translation_status = translated, status
    save(state)
    return translated, status


def _done(url, state, line_enabled):
    return url in state.delivered_urls and (not line_enabled or url in state.line_delivered_urls)


def _maintain_success_history(state: DeliveryState, now: datetime) -> bool:
    """旧履歴の移行日時を記録し、再開に不要な期限切れの成功履歴を削除する。"""
    changed = False
    cutoff = now - SUCCESS_HISTORY_RETENTION
    for urls, delivered_at in (
        (state.delivered_urls, state.slack_delivered_at),
        (state.line_delivered_urls, state.line_delivered_at),
    ):
        if urls is None:
            continue
        missing = urls - delivered_at.keys()
        delivered_at.update(dict.fromkeys(missing, now))
        expired = {
            url
            for url, stamp in delivered_at.items()
            if stamp <= cutoff and url not in state.pending
        }
        urls.difference_update(expired)
        for url in expired:
            del delivered_at[url]
        changed = changed or bool(missing or expired)
    return changed


def run(
    feeds: Sequence[str],
    fetch: FetchFeed,
    translate: TranslateArticle,
    send: SendDigest,
    state: DeliveryState,
    month: str,
    save_state: SaveState,
    *,
    daily_limit: int | None = None,
    monthly_limit: int = 300,
    start_at: datetime | None = None,
    now: datetime | None = None,
    send_line: SendDigest | None = None,
    send_line_batch: Callable | None = None,
    has_time: Callable[[], bool] = lambda: True,
    can_send_line: Callable[[], bool] | None = None,
    collect_since_last_run: bool = False,
    lookback_hours: int = 12,
    current_time: Callable[[], datetime] | None = None,
) -> Digest:
    """daily_limitはローカル検証用。Azureでは固定件数ではなく実行時間で区切る。"""
    if not 1 <= len(feeds) <= 50:
        raise ValueError("Configure between one and fifty feeds")
    if daily_limit is not None and (type(daily_limit) is not int or daily_limit < 1):
        raise ValueError("Article limit must be positive")
    if type(monthly_limit) is not int or not 0 <= monthly_limit <= 1_000_000:
        raise ValueError("Invalid translation limit")
    if start_at is not None and start_at.utcoffset() is None:
        raise ValueError("start_at must have a timezone")
    now = now or datetime.now(UTC)
    if now.utcoffset() is None:
        raise ValueError("now must have a timezone")

    def refresh_month():
        # 月は翻訳の開始時点で判定。実行中の月・年またぎでも次の記事から新しい枠を使う。
        active_month = month
        if current_time is not None:
            stamp = current_time()
            if stamp.utcoffset() is None:
                raise ValueError("current_time must have a timezone")
            active_month = stamp.astimezone(JST).strftime("%Y-%m")
        if state.month != active_month:
            state.month, state.translation_attempts = active_month, 0
            save_state(state)

    refresh_month()
    line_enabled = send_line is not None or send_line_batch is not None
    can_send_line = can_send_line or has_time
    if _maintain_success_history(state, now.astimezone(UTC)):
        save_state(state)
    if line_enabled and state.line_delivered_urls is None:
        # LINEを追加しただけで過去のSlack記事を再送しない。
        state.line_delivered_urls = set(state.delivered_urls)
        state.line_delivered_at = dict(state.slack_delivered_at)
        save_state(state)

    # 無効にしたRSSの未送信記事も対象外にする。
    state.pending = {u: p for u, p in state.pending.items() if p.source in feeds}
    state.line_uncertain_urls.intersection_update(state.pending)
    if state.line_inflight and (
        not line_enabled
        or any(a["url"] not in state.pending for a in state.line_inflight["articles"])
    ):
        state.line_inflight = None
    notices = []
    failed_feeds, skipped_undated, collection_deferred = _collect(
        feeds,
        fetch,
        state,
        save_state,
        now,
        start_at,
        collect_since_last_run,
        lookback_hours,
        notices,
        has_time,
    )
    selected = sorted(
        state.pending.values(),
        key=lambda p: p.article.published_at or datetime.min.replace(tzinfo=UTC),
        reverse=True,
    )
    if daily_limit is not None:
        selected = selected[:daily_limit]
    delivered = {}
    # 保存済み訳文は新着の翻訳待ちに巻き込まず、LINE送信へ進める。
    line_ready = {
        item.article.url: item.translated
        for item in selected
        if send_line_batch is not None
        and item.translated is not None
        and item.article.url not in state.line_delivered_urls
        and item.article.url not in state.line_uncertain_urls
    }
    translation_failures = sent_slack = sent_line = 0
    translation_limited = False
    deferred = collection_deferred
    errors = []

    # 新しい記事から処理し、送信先ごとに成功を確定する。
    for item in selected:
        url = item.article.url
        if _done(url, state, line_enabled):
            state.pending.pop(url, None)
            continue
        if not has_time():
            deferred = True
            break
        refresh_month()
        try:
            article, status = _prepare(item, translate, state, save_state, monthly_limit)
        except TranslationDeferred:
            notices.append("翻訳の受付待ち: 未送信記事は次回へ引き継ぎます。")
            deferred = True
            break
        if status == "failed":
            translation_failures += 1
            notices.append("翻訳失敗: 原文を配信")
        elif status == "limited":
            translation_limited = True
            notices.append("月間翻訳上限: 原文を配信")
        if not has_time():
            deferred = True
            break
        if url not in state.delivered_urls:
            try:
                send(Digest((article,)))
            except Exception as error:
                errors.append(error)
                notices.append("Slack送信失敗: 未送信の記事は次回再試行")
            else:
                state.delivered_urls.add(url)
                delivered_at = current_time() if current_time else now
                state.slack_delivered_at[url] = delivered_at.astimezone(UTC)
                sent_slack += 1
                delivered[url] = article
                logging.info(
                    "Azure news article sent: destination=Slack source=%s url=%s", item.source, url
                )
                save_state(state)
        if (
            line_enabled
            and url not in state.line_delivered_urls
            and url not in state.line_uncertain_urls
        ):
            if send_line_batch is not None:
                line_ready[url] = article
            else:
                try:
                    send_line(Digest((article,)))
                except Exception as error:
                    errors.append(error)
                    notices.append("LINE送信失敗: 未送信の記事は次回再試行")
                else:
                    state.line_delivered_urls.add(url)
                    state.line_delivered_at[url] = (
                        current_time() if current_time else now
                    ).astimezone(UTC)
                    sent_line += 1
                    delivered[url] = article
                    save_state(state)
        if _done(url, state, line_enabled):
            # 配信済みの記事内容は削除。分析用履歴は作らない。
            state.pending.pop(url, None)
            save_state(state)

    # LINEはまとめて送信し、リクエスト単位で成功を保存する。
    if line_ready and can_send_line():
        line_before = set(state.line_delivered_urls)
        try:
            outcome = send_line_batch(Digest(tuple(line_ready.values())))
            if outcome.notice:
                notices.append(outcome.notice)
        except Exception as error:
            errors.append(error)
            notices.append("LINE送信失敗: 未送信の記事は次回再試行")
        # 途中のバッチだけ成功した場合も、保存済みの成功URLから実績を集計する。
        line_new = state.line_delivered_urls - line_before
        sent_line = len(line_new)
        for url in line_new:
            item = state.pending.get(url)
            if item is not None:
                delivered[url] = item.translated or item.article
    elif line_ready:
        deferred = True
    state.pending = {u: p for u, p in state.pending.items() if not _done(u, state, line_enabled)}
    remaining = len(state.pending)
    uncertain = len(state.line_uncertain_urls)
    if uncertain:
        notices.append(
            f"⚠ LINE {uncertain}件は送信結果が未確定です。"
            "重複を避けるため自動再送を保留しています。"
            "新着の配信は続けます。対象URLは実行ログに記録しています。"
        )
    if remaining > uncertain:
        notices.append(f"未配信{remaining - uncertain}件: 次回へ引き継ぎます。")
    if skipped_undated:
        notices.append(f"日時不明: {skipped_undated}件を除外")
    save_state(state)
    digest = Digest(
        tuple(delivered.values()),
        tuple(dict.fromkeys(notices)),
        failed_feeds,
        len(feeds),
        translation_failures=translation_failures,
        remaining=remaining,
        skipped_undated=skipped_undated,
        translation_limited=translation_limited,
        delivery_failures=len(errors),
        is_summary=True,
        sent_slack=sent_slack,
        sent_line=sent_line,
        line_enabled=line_enabled,
        deferred=deferred,
        translation_attempts=state.translation_attempts,
        translation_limit=monthly_limit,
        held_line=uncertain,
    )
    send(digest)
    if errors:
        raise errors[0]
    return digest
