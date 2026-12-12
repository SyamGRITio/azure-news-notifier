import json
from datetime import UTC, datetime, timedelta

import pytest

from notifier.core import run
from notifier.models import Article, DeliveryState, Digest, PendingArticle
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
    assert settings.lookback_hours == 12
    assert len(settings.feeds) == 9


@pytest.mark.parametrize("previous_success", [False, True])
def test_twelve_hour_overlap_keeps_boundary_after_fetch_failure(previous_success):
    evening = NOW.replace(hour=20)
    base = NOW if previous_success else evening
    boundary = base - timedelta(hours=12)
    state = DeliveryState()
    if previous_success:
        state.feed_cursors["feed"] = NOW.isoformat()

    def fail_fetch(_):
        raise OSError("RSS unavailable")

    def deliver(fetch):
        return run(
            ["feed"],
            fetch,
            lambda article: article,
            lambda _: None,
            state,
            "2026-12",
            lambda _: None,
            now=evening,
            collect_since_last_run=True,
        )

    assert deliver(fail_fetch).failed_feeds == 1
    assert state.feed_cursors.get("feed") == (NOW.isoformat() if previous_success else None)
    entries = rss(
        ("before", "更新", (boundary - timedelta(seconds=1)).isoformat()),
        ("boundary", "更新", boundary.isoformat()),
        ("future", "更新", (evening + timedelta(seconds=1)).isoformat()),
    )
    assert [article.url for article in deliver(lambda _: entries).articles] == [
        "https://example.com/boundary"
    ]
    assert not deliver(lambda _: entries).articles


def test_success_history_migrates_once_and_expires_without_losing_pending(tmp_path):
    path = tmp_path / "state.json"
    store = JsonStateStore(path)
    slack = "https://example.com/slack"
    line = "https://example.com/line"
    partial = "https://example.com/partial"
    legacy_state = {
        "month": "2026-12",
        "translation_attempts": 7,
        "delivered_urls": [slack, partial],
        "line_delivered_urls": [line],
        "line_day": "2027-01-30",
        "line_requests_today": 3,
        "line_month": "2027-01",
        "line_month_used": 9,
    }
    path.write_text(json.dumps(legacy_state), encoding="utf-8")

    def run_at(stamp, state):
        return run(
            ["feed"],
            lambda _: rss(),
            lambda _: pytest.fail("Must reuse translation"),
            lambda digest: digest.is_summary or pytest.fail("Must not resend Slack"),
            state,
            state.month,
            store.save,
            now=stamp,
            send_line_batch=lambda _: pytest.fail("Uncertain LINE must stay held"),
        )

    state = store.load()
    translated = Article("訳文", "概要", partial, NOW)
    state.pending[partial] = PendingArticle(Article("English", "Text", partial), "feed", translated)
    state.line_uncertain_urls.add(partial)
    run_at(NOW, state)
    migrated_at = NOW.astimezone(UTC)
    before_expiry = NOW + timedelta(days=60, seconds=-1)
    run_at(before_expiry, store.load())
    state = store.load()
    assert state.slack_delivered_at[slack] == state.line_delivered_at[line] == migrated_at
    run_at(NOW + timedelta(days=60), state)
    state = store.load()
    assert state.delivered_urls == {partial}
    assert state.line_delivered_urls == set()
    assert state.pending[partial].translated == translated
    assert state.line_uncertain_urls == {partial}
    assert state.translation_attempts == 7
    assert state.line_requests_today == 3
    assert state.line_month_used == 9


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
    saved = store.load()
    assert saved.pending == {}
    assert saved.slack_delivered_at["https://example.com/a"] == NOW.astimezone(UTC)
    assert saved.line_delivered_at["https://example.com/a"] == now.astimezone(UTC)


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


def test_no_api_request_does_not_consume_translation_budget(tmp_path):
    from notifier.translation import FoundryTranslator

    store = JsonStateStore(tmp_path / "state.json")
    http = TranslationHttp()
    translator = FoundryTranslator(
        "https://example.openai.azure.com",
        "gpt-5-nano",
        lambda: "fake",
        http,
        seconds_left=lambda: 44,
    )
    state = DeliveryState("2026-12", 299)
    result = run(
        ["feed"],
        lambda _: rss(("a", "English", NOW.isoformat())),
        translator.translate,
        lambda _: None,
        state,
        "2026-12",
        store.save,
        now=NOW,
    )
    assert result.deferred and result.remaining == 1
    assert http.calls == 0
    assert store.load().translation_attempts == 299


@pytest.mark.parametrize(
    "before,after",
    [
        ("2026-11-30T23:59:00+09:00", "2026-12-01T00:01:00+09:00"),
        ("2026-12-31T23:59:00+09:00", "2027-01-01T00:01:00+09:00"),
    ],
)
def test_translation_budget_rolls_over_during_run_without_clearing_dedup(before, after):
    clock = [datetime.fromisoformat(before)]
    later = datetime.fromisoformat(after)
    history = {"https://example.com/already-sent"}
    state = DeliveryState(before[:7], 299, set(history))
    calls = []

    def translate(article):
        calls.append(article.url)
        clock[0] = later
        return article

    result = run(
        ["feed"],
        lambda _: rss(("a", "English A", before), ("b", "English B", before)),
        translate,
        lambda _: None,
        state,
        before[:7],
        lambda _: None,
        now=clock[0],
        current_time=lambda: clock[0],
    )
    assert len(calls) == 2
    assert state.month == after[:7] and state.translation_attempts == 1
    assert history <= state.delivered_urls
    assert not result.translation_limited


def test_same_month_second_run_does_not_reset_translation_budget(tmp_path):
    store = JsonStateStore(tmp_path / "state.json")
    state = DeliveryState("2026-12", 299)
    calls = []
    for key in ("a", "b"):
        run(
            ["feed"],
            lambda _, key=key: rss((key, "English", NOW.isoformat())),
            lambda a: calls.append(a.url) or a,
            lambda _: None,
            state,
            "2026-12",
            store.save,
            now=NOW,
        )
        state = store.load()
    assert len(calls) == 1 and state.translation_attempts == 300


def test_line_evening_uses_morning_budget_then_resets_next_day(tmp_path):
    store = JsonStateStore(tmp_path / "state.json")
    http = LineHttp()
    line = LineNotifier("fake", "U" + "0" * 32, http)
    state = DeliveryState(line_day="2026-12-01", line_requests_today=5)
    for key, now in (("a", NOW), ("b", NOW.replace(hour=20)), ("b", NOW.replace(day=2))):
        line.send_many(
            Digest((Article("題名", "", f"https://example.com/{key}"),)), state, store.save, now=now
        )
        state = store.load()
    assert len(http.posts) == 2
    assert state.line_requests_today == 1
    assert state.line_day == "2026-12-02"
    assert state.line_month_used == 2


def test_line_retry_across_year_respects_new_month_quota(tmp_path):
    store = JsonStateStore(tmp_path / "state.json")
    http = LineHttp()
    line = LineNotifier("fake", "U" + "0" * 32, http)
    digest = Digest((Article("題名", "", "https://example.com/a"),))
    original = http.post_json

    def lost(*args):
        raise OSError("response lost")

    http.post_json = lost
    with pytest.raises(OSError):
        line.send_many(
            digest,
            DeliveryState(),
            store.save,
            now=datetime.fromisoformat("2026-12-31T23:59:00+09:00"),
        )
    http.post_json = original
    http.used = 200
    state = store.load()
    result = line.send_many(
        digest, state, store.save, now=datetime.fromisoformat("2027-01-01T00:01:00+09:00")
    )
    assert result.sent == 0 and http.posts == []
    assert state.line_month == "2027-01" and state.line_month_used == 200
    assert state.line_requests_today == 0


def test_expired_uncertain_line_batch_holds_only_itself_and_sends_new_articles(tmp_path):
    from notifier.models import PendingArticle

    store = JsonStateStore(tmp_path / "state.json")
    http = LineHttp()
    line = LineNotifier("fake", "U" + "0" * 32, http)
    old = Article("古い記事", "概要", "https://example.com/old")
    new = Article("新着記事", "概要", "https://example.com/new")
    state = DeliveryState(line_delivered_urls=set())
    original = http.post_json

    def lost(*args):
        raise OSError("response lost")

    http.post_json = lost
    with pytest.raises(OSError):
        line.send_many(Digest((old,)), state, store.save, now=NOW)
    http.post_json = original
    state = store.load()
    state.delivered_urls.add(old.url)
    state.pending[old.url] = PendingArticle(old, "feed", old)
    messages = []
    result = run(
        ["feed"],
        lambda _: rss(("new", "新着記事", NOW.isoformat())),
        lambda _: pytest.fail("no new translation needed"),
        messages.append,
        state,
        "2026-12",
        store.save,
        now=NOW.replace(day=2),
        send_line_batch=lambda d: line.send_many(d, state, store.save, now=NOW.replace(day=2)),
    )
    assert result.sent_line == 1 and result.remaining == 1
    assert state.line_delivered_urls == {new.url}
    assert store.load().line_uncertain_urls == {old.url}
    assert state.line_inflight is None
    assert list(state.pending) == [old.url]
    assert all(old.url not in str(payload) for payload, _ in http.posts)
    assert any("未確定" in n for n in result.notices)
    from notifier.notifications.slack import build_payload

    text = build_payload(result)["text"]
    assert "確認が必要" in text and "次回へ引き継ぎ" not in text
    state = store.load()
    again = run(
        ["feed"],
        lambda _: b"<rss><channel/></rss>",
        lambda _: pytest.fail("Do not translate a held article again"),
        lambda _: None,
        state,
        "2026-12",
        store.save,
        now=NOW.replace(day=2, hour=20),
        send_line_batch=lambda _: pytest.fail("Do not retry a held article"),
    )
    assert again.sent_line == 0 and again.held_line == 1
    assert again.remaining == 1


def test_line_midnight_during_sending_refreshes_day_and_month():
    http = LineHttp()
    line = LineNotifier("fake", "U" + "0" * 32, http)
    clock = [datetime.fromisoformat("2026-12-31T23:59:00+09:00")]
    original = http.post_json

    def next_month(*args):
        result = original(*args)
        clock[0] = datetime.fromisoformat("2027-01-01T00:01:00+09:00")
        return result

    http.post_json = next_month
    articles = tuple(
        Article("記事", "概" * 180, "https://example.com/" + "a" * 1900 + str(i)) for i in range(20)
    )
    state = DeliveryState()
    result = line.send_many(Digest(articles), state, lambda _: None, clock=lambda: clock[0])
    assert result.sent == 20 and len(http.posts) == 2
    assert state.line_day == "2027-01-01" and state.line_requests_today == 1
    assert state.line_month == "2027-01" and state.line_month_used == 1


def test_new_translation_wait_does_not_block_saved_line_delivery(tmp_path):
    from notifier.models import PendingArticle
    from notifier.translation import TranslationDeferred

    old = Article("保存済み訳文", "概要", "https://example.com/old", NOW.replace(day=1, hour=6))
    store = JsonStateStore(tmp_path / "state.json")
    state = DeliveryState("2026-12", 1, {old.url}, set())
    state.pending[old.url] = PendingArticle(old, "feed", old)
    http = LineHttp()
    line = LineNotifier("fake", "U" + "0" * 32, http)

    def wait_for_translation(_):
        raise TranslationDeferred("wait", request_sent=False)

    result = run(
        ["feed"],
        lambda _: rss(("new", "English new", NOW.isoformat())),
        wait_for_translation,
        lambda _: None,
        state,
        "2026-12",
        store.save,
        now=NOW,
        send_line_batch=lambda digest: line.send_many(digest, state, store.save, now=NOW),
    )
    assert result.deferred and result.sent_slack == 0 and result.sent_line == 1
    assert store.load().line_delivered_urls == {old.url}
    assert set(store.load().pending) == {"https://example.com/new"}
    assert store.load().translation_attempts == 1


def test_model_request_settings_are_loaded_from_the_same_file(tmp_path):
    data = json.loads(load_settings().path.read_text(encoding="utf-8"))
    data["foundry"].update(
        deployment="another-deployment",
        requests_per_minute=7,
        reasoning_effort=None,
        max_completion_tokens=800,
    )
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    settings = load_settings(path)
    assert settings.deployment == "another-deployment"
    assert settings.requests_per_minute == 7
    assert settings.tokens_per_minute == 20000
    assert settings.reasoning_effort is None
    assert settings.max_completion_tokens == 800


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("requests_per_minute", 0),
        ("max_completion_tokens", True),
        ("max_completion_tokens", 4097),
        ("reasoning_effort", "unknown"),
    ],
)
def test_invalid_model_request_settings_fail_before_network(tmp_path, key, value):
    data = json.loads(load_settings().path.read_text(encoding="utf-8"))
    data["foundry"][key] = value
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        load_settings(path)
