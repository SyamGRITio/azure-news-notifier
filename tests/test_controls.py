import json
from datetime import datetime

import pytest

from notifier.core import run
from notifier.models import Article, DeliveryState, Digest
from notifier.notifications.line import LineNotifier
from notifier.settings import load_settings
from notifier.state_store import JsonStateStore

NOW = datetime.fromisoformat("2026-12-01T08:00:00+09:00")


def rss(*items):
    return (
        "<rss><channel>"
        + "".join(
            f"<item><title>{title}</title><link>https://example.com/{key}</link>"
            f"<pubDate>{date}</pubDate><description>概要</description></item>"
            for key, title, date in items
        )
        + "</channel></rss>"
    ).encode()


def test_single_settings_file_selects_feeds_and_builds_two_timer_hours():
    settings = load_settings()
    assert settings.monthly_limit == 300
    assert settings.schedule == "0 0 11,23 * * *"
    assert settings.line_daily_limit == 6
    assert settings.requests_per_minute == 20
    assert len(settings.feeds) == 9


def test_invalid_settings_rejected_before_network(tmp_path):
    data = json.loads(load_settings().path.read_text(encoding="utf-8"))
    data["delivery"]["monthly_translation_limit"] = True
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        load_settings(path)


def test_no_article_count_cap_and_latest_first():
    items = [(str(i), "更新", f"2026-12-01T07:{i:02d}:00+09:00") for i in range(40)]
    result = run(
        ["feed"],
        lambda _: rss(*items),
        lambda a: a,
        lambda _: None,
        DeliveryState(),
        "2026-12",
        lambda _: None,
        now=NOW,
        start_at=NOW.replace(hour=0),
    )
    assert len(result.articles) == 40
    assert result.articles[0].url.endswith("/39")


def test_first_upgrade_skips_historical_backlog_but_later_resumes_pending(tmp_path):
    store = JsonStateStore(tmp_path / "state.json")
    calls = []
    xml = rss(
        ("old", "English old", "2026-11-18T08:00:00+09:00"),
        ("new", "English new", "2026-12-01T07:00:00+09:00"),
    )

    def stop_after_translation(article):
        calls.append(article.url)
        return Article("訳文", "概要", article.url, article.published_at)

    state = store.load()
    result = run(
        ["feed"],
        lambda _: xml,
        stop_after_translation,
        lambda _: None,
        state,
        "2026-12",
        store.save,
        now=NOW,
        collect_since_last_run=True,
        has_time=lambda: len(calls) == 0,
    )
    assert result.deferred
    assert not state.delivered_urls
    assert list(state.pending) == ["https://example.com/new"]
    assert store.load().pending["https://example.com/new"].translated.title == "訳文"
    result = run(
        ["feed"],
        lambda _: b"<rss><channel/></rss>",
        lambda _: pytest.fail("Translation must be reused"),
        lambda _: None,
        store.load(),
        "2026-12",
        store.save,
        now=NOW,
        collect_since_last_run=True,
    )
    assert len(result.articles) == 1
    assert store.load().pending == {}
    assert store.load().translation_attempts == 1


def test_month_300_budget_and_state_roundtrip(tmp_path):
    store = JsonStateStore(tmp_path / "state.json")
    state = DeliveryState("2026-12", 299)
    calls = []
    result = run(
        ["feed"],
        lambda _: rss(
            ("a", "English A", "2026-12-01T07:00:00+09:00"),
            ("b", "English B", "2026-12-01T06:00:00+09:00"),
        ),
        lambda a: calls.append(a.url) or a,
        lambda _: None,
        state,
        "2026-12",
        store.save,
        now=NOW,
        monthly_limit=300,
    )
    assert len(calls) == 1
    assert store.load().translation_attempts == 300
    assert result.translation_limited


class LineHttp:
    def __init__(self, used=0, limit=200):
        self.used = used
        self.limit = limit
        self.posts = []

    def get(self, url, headers=None):
        if url.endswith("/consumption"):
            return json.dumps({"totalUsage": self.used}).encode()
        return json.dumps({"type": "limited", "value": self.limit}).encode()

    def post_json(self, url, payload, headers=None):
        self.posts.append((payload, headers))
        return b"{}"


def test_line_groups_articles_without_changing_content_or_exceeding_text_limit():
    http = LineHttp()
    notifier = LineNotifier("fake-token", "U" + "0" * 32, http)
    articles = tuple(Article(f"題名{i}", "概要", f"https://example.com/{i}") for i in range(30))
    state = DeliveryState(line_delivered_urls=set())
    result = notifier.send_many(Digest(articles), state, lambda _: None, now=NOW)
    assert result.sent == 30
    assert len(http.posts) == 1
    messages = http.posts[0][0]["messages"]
    assert len(messages) <= 5
    assert all(len(m["text"]) <= 5000 for m in messages)
    combined = "\n".join(m["text"] for m in messages)
    assert all(a.title in combined and a.url in combined for a in articles)
    assert state.line_requests_today == 1
    assert len(state.line_delivered_urls) == 30


@pytest.mark.parametrize("used,today", [(200, 0), (0, 6)])
def test_line_preserves_pending_when_month_or_day_has_no_room(used, today):
    http = LineHttp(used=used)
    notifier = LineNotifier("fake-token", "U" + "0" * 32, http)
    state = DeliveryState(
        line_delivered_urls=set(), line_day="2026-12-01", line_requests_today=today
    )
    result = notifier.send_many(
        Digest((Article("題名", "", "https://example.com/a"),)), state, lambda _: None, now=NOW
    )
    assert result.sent == 0
    assert result.notice
    assert http.posts == []


def test_failed_line_request_reuses_idempotency_key_on_restart(tmp_path):
    http = LineHttp()
    store = JsonStateStore(tmp_path / "state.json")
    notifier = LineNotifier("fake-token", "U" + "0" * 32, http)
    original_post = http.post_json

    def uncertain(url, payload, headers=None):
        original_post(url, payload, headers)
        raise OSError("response lost")

    http.post_json = uncertain
    state = DeliveryState(line_delivered_urls=set())
    digest = Digest((Article("題名", "", "https://example.com/a"),))
    with pytest.raises(OSError):
        notifier.send_many(digest, state, store.save, now=NOW)
    http.post_json = original_post
    notifier.send_many(digest, store.load(), store.save, now=NOW)
    assert http.posts[0][1]["X-Line-Retry-Key"] == http.posts[1][1]["X-Line-Retry-Key"]
    assert store.load().line_requests_today == 1


def test_line_large_digest_stops_at_six_requests_and_preserves_articles():
    http = LineHttp()
    line = LineNotifier("fake", "U" + "0" * 32, http)
    articles = tuple(
        Article("題名", "概" * 180, "https://example.com/" + "a" * 1900 + str(i)) for i in range(80)
    )
    state = DeliveryState(line_delivered_urls=set())
    result = line.send_many(Digest(articles), state, lambda _: None, now=NOW)
    assert len(http.posts) == 6
    assert result.sent < len(articles)
    assert result.sent == len(state.line_delivered_urls)
    assert state.line_requests_today == 6
    assert all(len(p["messages"]) <= 5 for p, _ in http.posts)
    assert all(len(m["text"]) <= 5000 for p, _ in http.posts for m in p["messages"])


def test_line_quota_api_failure_does_not_send():
    http = LineHttp()

    def fail(*args):
        raise OSError("quota unavailable")

    http.get = fail
    with pytest.raises(OSError):
        LineNotifier("fake", "U" + "0" * 32, http).send_many(
            Digest((Article("題名", "", "https://example.com/a"),)),
            DeliveryState(),
            lambda _: None,
            now=NOW,
        )
    assert http.posts == []


def test_line_result_unknown_then_next_day_reserves_new_day_budget(tmp_path):
    http = LineHttp()
    line = LineNotifier("fake", "U" + "0" * 32, http)
    store = JsonStateStore(tmp_path / "state.json")
    digest = Digest((Article("題名", "", "https://example.com/a"),))
    original = http.post_json

    def fail(*args):
        raise OSError("connection lost")

    http.post_json = fail
    with pytest.raises(OSError):
        line.send_many(digest, DeliveryState(), store.save, now=NOW.replace(hour=23))
    http.post_json = original
    line.send_many(digest, store.load(), store.save, now=NOW.replace(day=2, hour=8))
    assert store.load().line_day == "2026-12-02"
    assert store.load().line_requests_today == 1


def test_line_only_retry_reuses_translation_and_removes_completed_content(tmp_path):
    store = JsonStateStore(tmp_path / "state.json")
    state = DeliveryState()
    http = LineHttp(used=200)
    line = LineNotifier("fake", "U" + "0" * 32, http)
    translations = []
    xml = rss(("a", "English", "2026-12-01T07:00:00+09:00"))

    def batch(digest):
        return line.send_many(digest, state, store.save, now=NOW)

    first = run(
        ["feed"],
        lambda _: xml,
        lambda a: translations.append(a) or a,
        lambda _: None,
        state,
        "2026-12",
        store.save,
        now=NOW,
        send_line_batch=batch,
    )
    assert first.sent_slack == 1 and first.sent_line == 0
    assert first.remaining == 1
    state = store.load()
    http.used = 0
    # ローカルの予約値も月間上限として保持するので、実際の次月で再開する。
    now = NOW.replace(month=1, year=2027)

    def next_batch(digest):
        return line.send_many(digest, state, store.save, now=now)

    second = run(
        ["feed"],
        lambda _: b"<rss><channel/></rss>",
        lambda _: pytest.fail("already translated"),
        lambda _: None,
        state,
        "2027-01",
        store.save,
        now=now,
        send_line_batch=next_batch,
    )
    assert second.sent_slack == 0 and second.sent_line == 1
    assert len(translations) == 1
    assert store.load().pending == {}


def test_collection_failure_does_not_advance_feed_cursor():
    state = DeliveryState(feed_cursors={"feed": NOW.isoformat()})
    run(
        ["feed"],
        lambda _: b"broken xml",
        lambda a: a,
        lambda _: None,
        state,
        "2026-12",
        lambda _: None,
        now=NOW.replace(day=2),
        collect_since_last_run=True,
    )
    assert state.feed_cursors["feed"] == NOW.isoformat()


class Clock:
    def __init__(self):
        self.now = 0.0
        self.waits = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


class TranslationHttp:
    def __init__(self, throttle=False, retry_after="7"):
        self.calls = 0
        self.throttle = throttle
        self.retry_after = retry_after

    def post_json(self, url, payload, headers=None):
        self.calls += 1
        if self.throttle and self.calls == 1:
            from urllib.error import HTTPError

            raise HTTPError(url, 429, "throttled", {"Retry-After": self.retry_after}, None)
        return json.dumps(
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps({"title": "訳文", "summary": "概要"})},
                    }
                ]
            }
        ).encode()


def test_20rpm_pacing_does_not_wait_61_seconds(monkeypatch):
    from notifier.translation import FoundryTranslator

    clock = Clock()
    monkeypatch.setattr("notifier.translation.time.monotonic", clock.monotonic)
    monkeypatch.setattr("notifier.translation.time.sleep", clock.sleep)
    http = TranslationHttp()
    translator = FoundryTranslator(
        "https://example.openai.azure.com", "gpt-5-nano", lambda: "fake", http
    )
    article = Article("A", "B", "https://example.com/a")
    translator.translate(article)
    translator.translate(article)
    assert http.calls == 2
    assert clock.waits == pytest.approx([3.1])


def test_429_waits_retry_after_and_keeps_single_translation_reservation(monkeypatch):
    from notifier.translation import FoundryTranslator

    clock = Clock()
    monkeypatch.setattr("notifier.translation.time.monotonic", clock.monotonic)
    monkeypatch.setattr("notifier.translation.time.sleep", clock.sleep)
    http = TranslationHttp(throttle=True)
    translator = FoundryTranslator(
        "https://example.openai.azure.com", "gpt-5-nano", lambda: "fake", http
    )
    state = DeliveryState()
    result = run(
        ["feed"],
        lambda _: rss(("a", "English", "2026-12-01T07:00:00+09:00")),
        translator.translate,
        lambda _: None,
        state,
        "2026-12",
        lambda _: None,
        now=NOW,
    )
    assert http.calls == 2
    assert clock.waits == [7.0]
    assert result.articles[0].title == "訳文"
    assert state.translation_attempts == 1


def test_retry_after_exceeding_deadline_defers_without_raw_article_send(monkeypatch):
    from notifier.translation import FoundryTranslator

    monkeypatch.setattr("notifier.translation.time.sleep", lambda _: pytest.fail("long wait"))
    http = TranslationHttp(throttle=True, retry_after="900")
    translator = FoundryTranslator(
        "https://example.openai.azure.com",
        "gpt-5-nano",
        lambda: "fake",
        http,
        seconds_left=lambda: 100,
    )
    state = DeliveryState()
    messages = []
    result = run(
        ["feed"],
        lambda _: rss(("a", "English", "2026-12-01T07:00:00+09:00")),
        translator.translate,
        messages.append,
        state,
        "2026-12",
        lambda _: None,
        now=NOW,
    )
    assert result.deferred and result.remaining == 1
    assert http.calls == 1
    assert all(m.is_summary for m in messages)
    assert state.pending["https://example.com/a"].translated is None


def test_uncertain_line_batch_is_retried_before_newer_articles(tmp_path):
    http = LineHttp()
    store = JsonStateStore(tmp_path / "state.json")
    line = LineNotifier("fake", "U" + "0" * 32, http)
    old = Article("古い未送信", "概要", "https://example.com/old")
    new = Article("新着", "概要", "https://example.com/new")
    original = http.post_json

    def uncertain(url, payload, headers=None):
        original(url, payload, headers)
        raise OSError("response lost")

    http.post_json = uncertain
    with pytest.raises(OSError):
        line.send_many(Digest((old,)), DeliveryState(), store.save, now=NOW)
    http.post_json = original
    result = line.send_many(Digest((new,)), store.load(), store.save, now=NOW)
    assert result.sent == 2
    assert http.posts[0] == http.posts[1]
    assert store.load().line_delivered_urls == {old.url, new.url}


def test_initial_line_migration_keeps_legacy_exclusions_without_resending():
    url = "https://example.com/a"
    state = DeliveryState("2026-11", 30, {url})
    received = []
    run(
        ["feed"],
        lambda _: rss(("a", "日本語", "2026-12-01T07:00:00+09:00")),
        lambda _: pytest.fail("translation"),
        lambda _: None,
        state,
        "2026-11",
        lambda _: None,
        now=NOW,
        send_line=received.append,
    )
    assert state.translation_attempts == 30
    assert state.line_delivered_urls == {url}
    assert received == []


def test_settings_can_disable_sources_without_another_environment_variable(tmp_path):
    data = json.loads(load_settings().path.read_text(encoding="utf-8"))
    data["feeds"][7]["enabled"] = False
    data["delivery"]["monthly_translation_limit"] = 50
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    settings = load_settings(path)
    assert len(settings.feeds) == 8
    assert data["feeds"][7]["url"] not in settings.feeds
    assert settings.monthly_limit == 50
