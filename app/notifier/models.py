"""収集した記事と、配信に使う状態・結果。"""

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class Article:
    title: str
    summary: str
    url: str
    published_at: datetime | None = None


@dataclass
class PendingArticle:
    """未配信記事と再利用する翻訳結果。"""

    article: Article
    source: str
    translated: Article | None = None
    translation_status: str | None = None


@dataclass
class DeliveryState:
    month: str = ""
    translation_attempts: int = 0
    # 次回の配信から除外するURLです。API受付済みと、LINE導入時の引き継ぎを含みます。
    # 端末での受信・既読の記録ではありません。
    delivered_urls: set[str] = field(default_factory=set)
    line_delivered_urls: set[str] | None = None
    pending: dict[str, PendingArticle] = field(default_factory=dict)
    feed_cursors: dict[str, str] = field(default_factory=dict)
    line_day: str = ""
    line_requests_today: int = 0
    line_month: str = ""
    line_month_used: int = 0
    line_inflight: dict | None = None
    # 再送の重複防止期限を過ぎた、結果未確定のURL。成功履歴とは分けて保留する。
    line_uncertain_urls: set[str] = field(default_factory=set)
    slack_delivered_at: dict[str, datetime] = field(default_factory=dict)
    line_delivered_at: dict[str, datetime] = field(default_factory=dict)


@dataclass(frozen=True)
class Digest:
    articles: tuple[Article, ...]
    notices: tuple[str, ...] = ()
    failed_feeds: int = 0
    total_feeds: int = 0
    translation_failures: int = 0
    remaining: int = 0
    skipped_undated: int = 0
    translation_limited: bool = False
    delivery_failures: int = 0
    is_summary: bool = False
    test_message: bool = False
    sent_slack: int = 0
    sent_line: int = 0
    line_enabled: bool = False
    deferred: bool = False
    translation_attempts: int = 0
    translation_limit: int = 300
    held_line: int = 0

    @property
    def status(self) -> str:
        if self.total_feeds and self.failed_feeds == self.total_feeds:
            return "収集失敗"
        if self.failed_feeds or self.translation_failures or self.delivery_failures:
            return "一部失敗"
        if self.skipped_undated:
            return "配信完了（日時不明の記事あり）"
        if self.remaining or self.translation_limited:
            return "配信完了（上限あり）"
        return "配信完了"

    @property
    def heading(self) -> str:
        return f"{self.status}：{len(self.articles)}件"
