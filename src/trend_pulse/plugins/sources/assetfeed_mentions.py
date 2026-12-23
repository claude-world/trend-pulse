"""Stocks and coins ranked by daily mentions, via the AssetFeed Market Data API.

The plugin takes a short list of assets and orders them by how many times each
one was mentioned on the latest day the data covers. It makes one request per
asset and needs an API key:

    export ASSETFEED_API_KEY=...

The list can be replaced with your own, as class:identifier pairs. A stock or ETF
is written as its ticker, a coin as its slug (`bitcoin`, not `BTC`):

    export ASSETFEED_ASSETS=stock:AAPL,crypto:bitcoin,etf:SPY

Without a key this source returns no items. The data is daily and arrives with a
delay, so each item carries the day it belongs to.

API reference: https://assetfeed.com/market-data/api?utm_source=github&utm_medium=pr&utm_campaign=integrations&utm_content=trend-pulse
"""

from __future__ import annotations

import math
import os

import httpx

from ...plugins.base import PluginSource
from ...sources.base import TrendItem

_CLASSES = ("crypto", "stock", "etf", "forex", "commodity")

_DEFAULT_ASSETS = "crypto:bitcoin,crypto:ethereum,crypto:solana,stock:AAPL,stock:NVDA,stock:TSLA"


class AssetFeedMentionsSource(PluginSource):
    name = "assetfeed_mentions"
    description = "AssetFeed - stocks and coins ranked by daily mentions (set ASSETFEED_API_KEY)"
    requires_auth = True
    rate_limit = "one request per listed asset"
    category = "global"
    frequency = "daily"

    API_URL = "https://api.assetfeed.com/api/v2/get_chart_data"

    async def fetch_trending(self, geo: str = "", count: int = 20) -> list[TrendItem]:
        del geo  # mention counts are not split by country
        api_key = os.environ.get("ASSETFEED_API_KEY", "")
        if not api_key:
            return []

        charts = await self._fetch_charts(api_key, self._assets())
        return self._rank(charts, count)

    def _assets(self) -> list[tuple[str, str]]:
        raw = os.environ.get("ASSETFEED_ASSETS", "").strip() or _DEFAULT_ASSETS
        assets = []
        for entry in raw.split(","):
            asset_class, _, identifier = entry.strip().partition(":")
            if asset_class.lower() in _CLASSES and identifier:
                assets.append((asset_class.lower(), identifier))
        if not assets:
            raise ValueError("ASSETFEED_ASSETS needs class:identifier pairs, e.g. stock:AAPL,crypto:bitcoin")
        return assets

    async def _fetch_charts(self, api_key: str, assets: list[tuple[str, str]]) -> list[tuple]:
        """Return (class, identifier, name, {day: mentions}) for every asset that has data."""
        charts: list[tuple] = []
        failure: Exception | None = None

        async with httpx.AsyncClient(timeout=15) as client:
            for asset_class, identifier in assets:
                try:
                    resp = await client.get(
                        self.API_URL,
                        params={"class": asset_class, "identifier": identifier, "kind": "mentions", "days": 7},
                        headers={"X-Api-Token": api_key},
                    )
                    resp.raise_for_status()
                    data = resp.json()["data"]
                    # A null day is unknown, not zero
                    counts = {p["date"]: p["value"] for p in data["series"] if p["value"] is not None}
                    name = data["asset"].get("name") or identifier
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code in (401, 403, 429):
                        raise  # the other assets would be refused too
                    failure = exc
                    continue
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                    failure = exc
                    continue

                if counts:
                    charts.append((asset_class, identifier, name, counts))

        if not charts and failure:
            raise failure
        return charts

    def _rank(self, charts: list[tuple], count: int) -> list[TrendItem]:
        if not charts:
            return []

        # Only compare assets on a day that all of them have
        shared_days = set.intersection(*(set(counts) for *_, counts in charts))
        if not shared_days:
            return []
        day = max(shared_days)

        ranked = sorted(charts, key=lambda chart: chart[3][day], reverse=True)
        items = []
        for asset_class, identifier, name, counts in ranked[:count]:
            mentions = counts[day]
            items.append(TrendItem(
                keyword=name if asset_class == "crypto" else f"{name} ({identifier})",
                # Logarithmic, 100,000 mentions = 100, so quieter assets stay visible in the merged ranking
                score=round(min(20 * math.log10(mentions + 1), 100), 1),
                source=self.name,
                traffic=f"{mentions:,} mentions on {day}",
                category=asset_class,
                published=day,
                metadata={"class": asset_class, "identifier": identifier, "mentions": mentions, "day": day},
            ))
        return items


def register() -> AssetFeedMentionsSource:
    return AssetFeedMentionsSource()
