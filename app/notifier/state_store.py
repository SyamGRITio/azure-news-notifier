"""配信状態の保存。ローカルはJSON、Functionsはlease付きBlobを使う。"""

import json
import os
import re
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .feed_parser import is_article_url, parse_timestamp
from .models import Article, DeliveryState, PendingArticle


def _article_data(article: Article) -> dict:
    return {
        "title": article.title,
        "summary": article.summary,
        "url": article.url,
        "published_at": article.published_at.isoformat() if article.published_at else None,
    }


def _read_article(value: dict) -> Article:
    if (
        not isinstance(value, dict)
        or not all(isinstance(value.get(key), str) for key in ("title", "summary", "url"))
        or not is_article_url(value["url"])
    ):
        raise ValueError("Invalid pending article")
    published = value.get("published_at")
    return Article(
        value["title"],
        value["summary"],
        value["url"],
        parse_timestamp(published) if published is not None else None,
    )


def _encode(state: DeliveryState) -> bytes:
    data = {
        "month": state.month,
        "translation_attempts": state.translation_attempts,
        "delivered_urls": _history_data(state.delivered_urls, state.slack_delivered_at),
    }
    if state.line_delivered_urls is not None:
        data["line_delivered_urls"] = _history_data(
            state.line_delivered_urls, state.line_delivered_at
        )
    data.update(
        {
            "pending": {
                url: {
                    "article": _article_data(item.article),
                    "source": item.source,
                    "translated": _article_data(item.translated) if item.translated else None,
                    "translation_status": item.translation_status,
                }
                for url, item in state.pending.items()
            },
            "feed_cursors": state.feed_cursors,
            "line_day": state.line_day,
            "line_requests_today": state.line_requests_today,
            "line_month": state.line_month,
            "line_month_used": state.line_month_used,
            "line_inflight": state.line_inflight,
            "line_uncertain_urls": sorted(state.line_uncertain_urls),
        }
    )
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def _history_data(urls: set[str], delivered_at: dict[str, datetime]) -> dict[str, str | None]:
    return {
        url: delivered_at[url].astimezone(UTC).isoformat() if url in delivered_at else None
        for url in sorted(urls)
    }


def _read_history(value: object) -> tuple[set[str], dict[str, datetime]]:
    if isinstance(value, list) and all(isinstance(url, str) for url in value):
        return set(value), {}
    if isinstance(value, dict) and all(
        isinstance(url, str) and (stamp is None or isinstance(stamp, str))
        for url, stamp in value.items()
    ):
        return set(value), {
            url: parse_timestamp(stamp) for url, stamp in value.items() if stamp is not None
        }
    raise ValueError("Invalid delivery history; restore a valid backup before retrying")


def _decode(data: bytes) -> DeliveryState:
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("Invalid state file")
    month = value.get("month")
    attempts = value.get("translation_attempts")
    if (
        not isinstance(month, str)
        or (month != "" and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month))
        or type(attempts) is not int
        or not 0 <= attempts <= 1_000_000
    ):
        raise ValueError("Invalid state; restore a valid backup before retrying")
    urls, slack_delivered_at = _read_history(value.get("delivered_urls"))
    state = DeliveryState(month, attempts, urls, slack_delivered_at=slack_delivered_at)
    line_history = value.get("line_delivered_urls")
    if line_history is not None:
        state.line_delivered_urls, state.line_delivered_at = _read_history(line_history)
    pending, cursors = value.get("pending", {}), value.get("feed_cursors", {})
    if not isinstance(pending, dict) or not isinstance(cursors, dict):
        raise ValueError("Invalid delivery checkpoints")
    for url, item in pending.items():
        article = _read_article(item["article"])
        translated = _read_article(item["translated"]) if item.get("translated") else None
        if url != article.url or (translated and translated.url != url):
            raise ValueError("Pending URL does not match article")
        if not isinstance(item.get("source"), str):
            raise ValueError("Invalid pending source")
        status = item.get("translation_status")
        if status not in (None, "failed", "limited"):
            raise ValueError("Invalid translation status")
        state.pending[url] = PendingArticle(article, item["source"], translated, status)
    for url, cursor in cursors.items():
        if not isinstance(url, str):
            raise ValueError("Invalid feed cursor")
        parse_timestamp(cursor)
    state.feed_cursors = cursors
    for field in ("line_requests_today", "line_month_used"):
        count = value.get(field, 0)
        if type(count) is not int or count < 0:
            raise ValueError("Invalid LINE request count")
        setattr(state, field, count)
    for field, fmt in (("line_day", "%Y-%m-%d"), ("line_month", "%Y-%m")):
        stamp = value.get(field, "")
        if not isinstance(stamp, str):
            raise ValueError("Invalid LINE accounting period")
        if stamp:
            datetime.strptime(stamp, fmt)
        setattr(state, field, stamp)
    inflight = value.get("line_inflight")
    if inflight is not None:
        if (
            not isinstance(inflight, dict)
            or not all(isinstance(inflight.get(k), str) for k in ("key", "created_at", "recipient"))
            or not isinstance(inflight.get("articles"), list)
        ):
            raise ValueError("Invalid LINE checkpoint")
        parse_timestamp(inflight["created_at"])
        for article in inflight["articles"]:
            _read_article(article)
    state.line_inflight = inflight
    uncertain = value.get("line_uncertain_urls", [])
    if not isinstance(uncertain, list) or not all(
        isinstance(url, str) and is_article_url(url) for url in uncertain
    ):
        raise ValueError("Invalid uncertain LINE URLs")
    state.line_uncertain_urls = set(uncertain)
    return state


class JsonStateStore:
    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> DeliveryState:
        if not self._path.exists():
            return DeliveryState()
        return _decode(self._path.read_bytes())

    def save(self, state: DeliveryState) -> None:
        temporary_path = self._path.with_name(self._path.name + ".tmp")
        temporary_path.write_bytes(_encode(state))
        os.replace(temporary_path, self._path)


class AlreadyRunningError(RuntimeError):
    """別の実行が配信状態を使用中。"""


class LeaseLostError(RuntimeError):
    """排他を維持できないため、送信や状態更新を続けられない。"""


class BlobStateStore:
    _options = {"timeout": 10, "connection_timeout": 5, "read_timeout": 10, "retry_total": 0}

    def __init__(self, blob, *, renew_interval: float = 20) -> None:
        if not 0 < renew_interval < 30:
            raise ValueError("Lease renewal must be more frequent than every 30 seconds")
        self._blob = blob
        self._renew_interval = renew_interval
        self._lease = None
        self._io_lock = threading.RLock()
        self._stop = threading.Event()
        self._lost = threading.Event()

    def _renew(self) -> None:
        try:
            with self._io_lock:
                self._lease.renew(**self._options)
        except Exception:
            self._lost.set()
            raise LeaseLostError("Blob lock could not be renewed; stopping delivery") from None

    def _keep_lease(self) -> None:
        while not self._stop.wait(self._renew_interval):
            try:
                self._renew()
            except LeaseLostError:
                return

    def ensure_lock(self) -> None:
        if self._lease is None or self._lost.is_set():
            raise LeaseLostError("Blob lock is not held; stopping delivery")
        self._renew()

    @contextmanager
    def locked(self):
        from azure.core.exceptions import (
            HttpResponseError,
            ResourceExistsError,
            ResourceModifiedError,
        )

        if self._lease is not None:
            raise AlreadyRunningError("Delivery is already running")
        # 既存の状態は上書きしません。コンテナーは配置時に用意します。
        try:
            self._blob.upload_blob(_encode(DeliveryState()), overwrite=False, **self._options)
        except ResourceExistsError:
            pass
        try:
            self._lease = self._blob.acquire_lease(lease_duration=60, **self._options)
        except (ResourceExistsError, ResourceModifiedError):
            raise AlreadyRunningError("Another delivery holds the Blob lock") from None
        except HttpResponseError as error:
            if (
                error.status_code == 409
                and getattr(error, "error_code", None) == "LeaseAlreadyPresent"
            ):
                raise AlreadyRunningError("Another delivery holds the Blob lock") from None
            raise

        self._stop.clear()
        self._lost.clear()
        # 長い配信中も排他を維持します。バックグラウンド更新と送信直前の確認を併用します。
        worker = threading.Thread(target=self._keep_lease, daemon=True, name="blob-lease")
        worker.start()
        try:
            yield self
        finally:
            self._stop.set()
            worker.join(timeout=15)
            try:
                with self._io_lock:
                    self._lease.release(**self._options)
            except Exception:
                # プロセス停止や通信失敗でも、有限leaseは最後の更新から60秒で解放されます。
                pass
            finally:
                self._lease = None

    def load(self) -> DeliveryState:
        self.ensure_lock()
        with self._io_lock:
            return _decode(self._blob.download_blob(lease=self._lease, **self._options).readall())

    def save(self, state: DeliveryState) -> None:
        self.ensure_lock()
        with self._io_lock:
            self._blob.upload_blob(
                _encode(state), overwrite=True, lease=self._lease, **self._options
            )
