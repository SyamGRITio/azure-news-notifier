"""利用者が編集する通常設定はsettings.jsonの1枚に集める。秘密情報は含めない。"""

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
    line_recipient: str
    line_daily_limit: int

    @property
    def requests_per_minute(self) -> int:
        # この公開構成のgpt-5-nanoでは、現在確認した1ユニット=1RPM/1000TPMを使用。
        return self.foundry_capacity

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
    return Settings(
        path,
        tuple(feeds),
        feeds,
        hours,
        _integer(delivery["monthly_translation_limit"], 0, 1_000_000),
        _integer(delivery["run_seconds"], 60, 900),
        _integer(delivery["first_run_lookback_hours"], 1, 168),
        foundry["deployment"],
        _integer(foundry["capacity"], 1, 1000),
        line["recipient_id"],
        _integer(line["daily_request_limit"], 1, 6),
    )
