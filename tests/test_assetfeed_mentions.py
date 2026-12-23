"""Tests for the assetfeed_mentions plugin. All API responses are mocked."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from trend_pulse.plugins.registry import PluginRegistry
from trend_pulse.plugins.sources.assetfeed_mentions import AssetFeedMentionsSource

MODULE = "trend_pulse.plugins.sources.assetfeed_mentions"

# Seven days ending the day before yesterday, oldest first.
_LAST = datetime.now(timezone.utc).date() - timedelta(days=2)
DAYS = [(_LAST - timedelta(days=offset)).isoformat() for offset in range(6, -1, -1)]


def _series(values: list, asset_class: str, identifier: str, name: str) -> httpx.Response:
    payload = {
        "success": True,
        "data": {
            "asset": {"class": asset_class, "identifier": identifier, "name": name},
            "kind": "mentions",
            "unit": "mentions per day",
            "days": 7,
            "series": [{"date": day, "value": value} for day, value in zip(DAYS, values)],
        },
        "meta": None,
    }
    return _response(200, json=payload)


def _response(status: int, **kwargs) -> httpx.Response:
    request = httpx.Request("GET", AssetFeedMentionsSource.API_URL)
    return httpx.Response(status, request=request, **kwargs)


def _run(monkeypatch, assets: str, responses: list, count: int = 20):
    monkeypatch.setenv("ASSETFEED_API_KEY", "test-key")
    monkeypatch.setenv("ASSETFEED_ASSETS", assets)
    client = MagicMock()
    client.get = AsyncMock(side_effect=responses)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    with patch(f"{MODULE}.httpx.AsyncClient", return_value=client):
        items = asyncio.run(AssetFeedMentionsSource().fetch_trending(count=count))
    return items, client


def test_plugin_is_discovered():
    plugin = PluginRegistry.load_all(skip_errors=False)["assetfeed_mentions"]
    assert plugin.requires_auth
    assert plugin.frequency == "daily"


def test_without_key_makes_no_request(monkeypatch):
    monkeypatch.delenv("ASSETFEED_API_KEY", raising=False)
    with patch(f"{MODULE}.httpx.AsyncClient") as client_cls:
        assert asyncio.run(AssetFeedMentionsSource().fetch_trending()) == []
    client_cls.assert_not_called()


def test_ranks_stocks_and_coins_by_mentions_on_the_latest_day(monkeypatch):
    items, client = _run(monkeypatch, "stock:AAPL,crypto:bitcoin", [
        _series([900, 800, 700, 100, 90, 600, 500], "stock", "AAPL", "Apple Inc."),
        _series([10, 20, 30, 40, 50, 60, 70000], "crypto", "bitcoin", "Bitcoin"),
    ])

    assert [it.keyword for it in items] == ["Bitcoin", "Apple Inc. (AAPL)"]
    assert items[0].traffic == f"70,000 mentions on {DAYS[-1]}"
    assert items[0].published == DAYS[-1]
    assert items[0].category == "crypto"
    assert items[1].metadata == {"class": "stock", "identifier": "AAPL", "mentions": 500, "day": DAYS[-1]}
    assert 0 < items[1].score < items[0].score <= 100

    call = client.get.call_args_list[0]
    assert call.args[0] == "https://api.assetfeed.com/api/v2/get_chart_data"
    assert call.kwargs["params"] == {"class": "stock", "identifier": "AAPL", "kind": "mentions", "days": 7}
    assert call.kwargs["headers"] == {"X-Api-Token": "test-key"}


def test_compares_the_same_day_when_one_asset_is_behind(monkeypatch):
    items, _ = _run(monkeypatch, "stock:AAPL,crypto:bitcoin", [
        _series([1, 2, 3, 4, 5, 6, None], "stock", "AAPL", "Apple Inc."),
        _series([1, 2, 3, 4, 5, 60, 70], "crypto", "bitcoin", "Bitcoin"),
    ])

    assert [(it.published, it.metadata["mentions"]) for it in items] == [(DAYS[-2], 60), (DAYS[-2], 6)]


def test_null_day_is_not_zero_and_empty_asset_is_left_out(monkeypatch):
    items, _ = _run(monkeypatch, "stock:AAPL,stock:NEW", [
        _series([5, 5, 5, None, 5, 5, 8], "stock", "AAPL", "Apple Inc."),
        _series([None] * 7, "stock", "NEW", "Newco"),
    ])

    assert [it.metadata["identifier"] for it in items] == ["AAPL"]
    assert items[0].metadata["mentions"] == 8


def test_count_limits_the_result_and_one_bad_asset_is_skipped(monkeypatch):
    items, _ = _run(monkeypatch, "stock:NOPE, stock:AAPL, crypto:bitcoin, not-an-asset, bond:X", [
        _response(422, json={"success": False}),
        _series([1] * 7, "stock", "AAPL", "Apple Inc."),
        _series([9] * 7, "crypto", "bitcoin", "Bitcoin"),
    ], count=1)

    assert [it.keyword for it in items] == ["Bitcoin"]


@pytest.mark.parametrize("status", [401, 429])
def test_bad_key_or_limit_stops_after_one_request(monkeypatch, status):
    with pytest.raises(httpx.HTTPStatusError):
        _run(monkeypatch, "stock:AAPL,crypto:bitcoin", [_response(status, json={"success": False})] * 2)


def test_error_is_raised_when_no_asset_answers(monkeypatch):
    with pytest.raises(httpx.ConnectError):
        _run(monkeypatch, "stock:AAPL,crypto:bitcoin", [httpx.ConnectError("offline")] * 2)


def test_default_list_has_stocks_and_coins(monkeypatch):
    items, client = _run(monkeypatch, "", [_series([1] * 7, "crypto", "bitcoin", "Bitcoin")] * 6)

    classes = [call.kwargs["params"]["class"] for call in client.get.call_args_list]
    assert sorted(set(classes)) == ["crypto", "stock"]
    assert len(classes) == 6


def test_list_without_a_valid_entry_is_reported(monkeypatch):
    with pytest.raises(ValueError, match="ASSETFEED_ASSETS"):
        _run(monkeypatch, "AAPL,BTC", [])
