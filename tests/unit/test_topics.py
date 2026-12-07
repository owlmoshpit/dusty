from __future__ import annotations

import pytest
from dusty import topics


def test_station_subscriptions_and_publish_rights():
    assert topics.station_subscriptions("alpha") == ["dusty/v1/down/alpha/bridge/+", "dusty/v1/notice/alpha"]
    assert topics.station_may_publish("alpha", "dusty/v1/up/alpha/bridge/friends")
    assert topics.station_may_publish("alpha", "dusty/v1/status/alpha")
    assert not topics.station_may_publish("alpha", "dusty/v1/up/bravo/bridge/friends")
    assert not topics.station_may_publish("alpha", "dusty/v1/down/alpha/bridge/friends")
    assert not topics.station_may_publish("alpha", "dusty/v1/up/alpha/#")


def test_slug():
    assert topics.slug("#Garden Pi/2") == "garden-pi-2"
    assert topics.slug("+#") == "unnamed"
    assert topics.slug("x" * 60) == "x" * 48
    assert topics.slug("Grüße") == "gr-e"


def test_bridge_names_may_be_reserved_words():
    assert topics.check_bridge_name("relay") == "relay"
    with pytest.raises(topics.TopicError):
        topics.up_bridge("alpha", "Friends")


@pytest.mark.parametrize("f,ok", [("a/#", True), ("#", True), ("a/+/c", True), ("a#", False),
                                  ("a/#/b", False), ("a+/b", False), ("", False)])
def test_filter_validation(f, ok):
    assert topics.is_valid_filter(f) is ok
