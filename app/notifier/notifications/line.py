"""LINEは記事を箇条書きでまとめる。日次6送信とアカウント全体の月間枠を守る。"""

import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from urllib.error import HTTPError

from ..state_store import _article_data, _read_article

JST = timezone(timedelta(hours=9))
PUSH_URL = "https://api.line.me/v2/bot/message/push"
QUOTA_URL = "https://api.line.me/v2/bot/message/quota"


@dataclass(frozen=True)
class LineResult:
    sent: int
    notice: str | None = None


def _units(text):
    return len(text.encode("utf-16-le")) // 2


def _messages(articles, *, test=False):
    """記事を分断せず、1メッセージ5000文字・1リクエスト5メッセージ以内に分割する。"""
    heading = "【動作確認｜実RSS記事】" if test else "【Azure Functions｜RSS配信】"
    text = heading
    messages, included = [], []
    for article in articles:
        block = f"\n\n■ {article.title[:200]}\n"
        if article.summary:
            block += f"・{article.summary[:180]}\n"
        block += article.url
        if _units(text + block) > 5000:
            messages.append({"type": "text", "text": text})
            if len(messages) == 5:
                return messages, included
            text = heading
        if _units(text + block) > 5000:
            raise ValueError("Article is too long for LINE")
        text += block
        included.append(article)
    if included:
        messages.append({"type": "text", "text": text})
    return messages, included


class LineNotifier:
    def __init__(self, access_token, recipient_id, http, *, daily_limit=6):
        if not access_token.strip() or not re.fullmatch(r"[UCR][0-9a-fA-F]{32}", recipient_id):
            raise ValueError("LINE token and recipient ID are required")
        if not 1 <= daily_limit <= 6:
            raise ValueError("LINE daily request limit must be between 1 and 6")
        self._token, self._recipient, self._http = access_token, recipient_id, http
        self._daily_limit = daily_limit

    @property
    def _headers(self):
        return {"Authorization": "Bearer " + self._token}

    def _post(self, messages, retry_key):
        try:
            response = self._http.post_json(
                PUSH_URL,
                {"to": self._recipient, "messages": messages},
                {**self._headers, "X-Line-Retry-Key": retry_key},
            )
        except HTTPError as error:
            # 応答だけ失われた前回リクエストが受付済みなら、409を成功として確定する。
            if error.code == 409 and error.headers.get("x-line-accepted-request-id"):
                return
            raise
        if not isinstance(json.loads(response), dict):
            raise RuntimeError("Unexpected LINE response")

    def send(self, digest):
        """既存の手動プレビュー用。通常配信は残数確認付きsend_manyを使う。"""
        if digest.is_summary or not digest.articles:
            return
        messages, articles = _messages(digest.articles, test=digest.test_message)
        if len(articles) != len(digest.articles):
            raise ValueError("Preview exceeds one LINE request")
        self._post(messages, str(uuid.uuid4()))

    def _monthly_quota(self):
        """アカウント全体の残数を取得。取得失敗では送信しない。"""
        quota = json.loads(self._http.get(QUOTA_URL, self._headers))
        usage = json.loads(self._http.get(QUOTA_URL + "/consumption", self._headers))
        used = usage.get("totalUsage")
        if type(used) is not int or used < 0 or quota.get("type") not in ("limited", "none"):
            raise ValueError("Invalid LINE quota response")
        limit = quota.get("value") if quota["type"] == "limited" else None
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError("Invalid LINE monthly limit")
        return used, limit

    def send_many(self, digest, state, save, *, now=None, has_time=lambda: True, clock=None):
        if digest.is_summary or not digest.articles:
            return LineResult(0)
        # nowは固定日時のテスト用。本番は各送信前に現在時刻を取り直す。
        clock = clock or (lambda: now if now is not None else datetime.now(JST))
        if state.line_delivered_urls is None:
            state.line_delivered_urls = set()
        quota_month = None
        sent = 0

        def result(notice=None):
            return LineResult(sent, notice)

        while has_time():
            stamp = clock()
            if stamp.utcoffset() is None:
                raise ValueError("LINE accounting time must have a timezone")
            stamp = stamp.astimezone(JST)
            day, month = stamp.strftime("%Y-%m-%d"), stamp.strftime("%Y-%m")
            if state.line_day != day:
                state.line_day, state.line_requests_today = day, 0
            if state.line_month != month:
                state.line_month, state.line_month_used = month, 0
            if quota_month != month:
                used, limit = self._monthly_quota()
                # APIの反映遅延で、アプリが保存した予約数を小さく戻さない。
                state.line_month_used = max(state.line_month_used, used)
                quota_month = month
                save(state)

            remaining = [
                a
                for a in digest.articles
                if a.url not in state.line_delivered_urls and a.url not in state.line_uncertain_urls
            ]
            if not remaining:
                return result()
            inflight = state.line_inflight
            if inflight is not None:
                articles = [_read_article(a) for a in inflight["articles"]]
                if inflight["recipient"] != self._recipient:
                    state.line_inflight = None
                    save(state)
                    continue
                created = datetime.fromisoformat(inflight["created_at"])
                # LINEの重複防止キーは24時間有効。余裕を取り23時間を過ぎたら再送しない。
                # その記事だけ保留し、成功扱い・削除はせず、後続の新着を処理する。
                if stamp - created >= timedelta(hours=23):
                    for article in articles:
                        state.line_uncertain_urls.add(article.url)
                        logging.warning("Azure news LINE result uncertain: url=%s", article.url)
                    state.line_inflight = None
                    save(state)
                    continue
                # 新しい日・月での再試行にも枠を予約。受付済みだった場合は保守的に数える。
                reserved_day = inflight.get(
                    "reserved_day", created.astimezone(JST).strftime("%Y-%m-%d")
                )
                reserve_day = reserved_day != day
                reserve_month = reserved_day[:7] != month
                if reserve_day and state.line_requests_today >= self._daily_limit:
                    return result("LINEの日次送信枠に達しました。再送は保留します。")
                if reserve_month and limit is not None and state.line_month_used >= limit:
                    return result("LINEの月間送信枠がありません。Slack配信は継続します。")
                if reserve_day:
                    state.line_requests_today += 1
                    inflight["reserved_day"] = day
                    if reserve_month:
                        state.line_month_used += 1
                    save(state)
                messages, _ = _messages(articles)
            else:
                if state.line_requests_today >= self._daily_limit:
                    return result("LINEの日次送信枠に達しました。未送信記事は次回へ引き継ぎます。")
                if limit is not None and state.line_month_used >= limit:
                    return result("LINEの月間送信枠がありません。Slack配信は継続します。")
                messages, articles = _messages(remaining)
                inflight = {
                    "key": str(uuid.uuid4()),
                    "created_at": stamp.isoformat(),
                    "reserved_day": day,
                    "recipient": self._recipient,
                    "articles": [_article_data(a) for a in articles],
                }
                state.line_inflight = inflight
                state.line_requests_today += 1
                state.line_month_used += 1
                # 送信前に予約保存。同じキーで再開し、応答消失時の二重投稿を防ぐ。
                save(state)
            self._post(messages, inflight["key"])
            delivered_at = clock().astimezone(UTC)
            for article in articles:
                state.line_delivered_urls.add(article.url)
                state.line_delivered_at[article.url] = delivered_at
                logging.info("Azure news article sent: destination=LINE url=%s", article.url)
            state.line_inflight = None
            sent += len(articles)
            save(state)
        return result("LINE送信は残り時間不足のため次回へ引き継ぎます。")
