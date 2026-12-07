"""配信設定の読み込みと検証。"""

import json
from dataclasses import dataclass
from pathlib import Path

from .http_client import validate_https_url


@dataclass(frozen=True)
class Settings:
    path: Path
    feeds: tuple[str, ...]
    feed_names: dict[str, str]
    hours_jst: tuple[int, ...]
    monthly_limit: int
    run_seconds: int
    lookback_hours: int
    deployment: str
    foundry_capacity: int
    requests_per_minute: int
    reasoning_effort: str | None
    max_completion_tokens: int
    line_recipient: str
    line_daily_limit: int

    @property
    def tokens_per_minute(self) -> int:
        return self.foundry_capacity * 1000

    @property
    def schedule(self) -> str:
        utc_hours = sorted((hour - 9) % 24 for hour in self.hours_jst)
        return "0 0 " + ",".join(map(str, utc_hours)) + " * * *"


def _integer(value, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("settings.json: integer setting is outside the allowed range")
    return value


def load_settings(path: Path | None = None) -> Settings:
    path = path or Path(__file__).resolve().parent.parent / "settings.json"
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    delivery, foundry, line = value["delivery"], value["foundry"], value["line"]
    hours = tuple(_integer(h, 0, 23) for h in delivery["hours_jst"])
    if not hours or len(hours) != len(set(hours)):
        raise ValueError("settings.json: schedule hours must be nonempty and unique")
    feeds = {}
    for feed in value["feeds"]:
        if type(feed["enabled"]) is not bool or not isinstance(feed["name"], str):
            raise ValueError("settings.json: invalid feed selection")
        validate_https_url(feed["url"])
        if feed["enabled"]:
            feeds[feed["url"]] = feed["name"]
    if not 1 <= len(feeds) <= 50:
        raise ValueError("settings.json: enable between 1 and 50 feeds")
    if not isinstance(foundry["deployment"], str) or not isinstance(line["recipient_id"], str):
        raise ValueError("settings.json: invalid model or recipient")
    effort = foundry.get("reasoning_effort")
    if effort not in (None, "none", "minimal", "low", "medium", "high", "xhigh", "max"):
        raise ValueError("settings.json: invalid reasoning effort")
    return Settings(
        path=path,
        feeds=tuple(feeds),
        feed_names=feeds,
        hours_jst=hours,
        monthly_limit=_integer(delivery["monthly_translation_limit"], 0, 1_000_000),
        run_seconds=_integer(delivery["run_seconds"], 60, 900),
        lookback_hours=_integer(delivery["first_run_lookback_hours"], 1, 168),
        deployment=foundry["deployment"],
        foundry_capacity=_integer(foundry["capacity"], 1, 1000),
        requests_per_minute=_integer(foundry["requests_per_minute"], 1, 100_000),
        reasoning_effort=effort,
        max_completion_tokens=_integer(foundry["max_completion_tokens"], 1, 4096),
        line_recipient=line["recipient_id"],
        line_daily_limit=_integer(line["daily_request_limit"], 1, 6),
    )
