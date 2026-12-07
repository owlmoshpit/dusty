"""SimWorld: determinism, the forwarder seam, the enforced ACL (owner: T4)."""

from __future__ import annotations

import pytest
from dusty import topics, wire
from dusty.sim import DEFAULT_SUBSCRIPTIONS, Forward, LoopbackForwarder, SimWorld
from dusty.sim import timeline as tl
from sim.kit import tx_texts, world_with


def busy_world(seed):
    world = world_with(("alpha", "bravo", "charlie"), seed=seed,
                       mesh_kw={"loss": 0.3, "repeaters": 2})
    for i, user in enumerate(["Ann", "Bob", "Eve", "Cat", "Dee", "Fay"] * 3):
        world.at(15 * i, lambda u=world.user(user), i=i: u.say("dusty", f"message {i}"))
    world.at(100, lambda: world.user("Ann").dm("Cat", "direct"))
    return world.run_for(900)


def test_same_seed_same_timeline():
    a, b = busy_world(5), busy_world(5)
    assert list(a.timeline) == list(b.timeline)
    assert len(a.timeline) > 100
    assert [(r.topic, r.payload) for r in a.broker.log] == [(r.topic, r.payload) for r in b.broker.log]
    assert a.airtime("bravo") == b.airtime("bravo")


def test_different_seed_different_timeline():
    assert list(busy_world(5).timeline) != list(busy_world(6).timeline)


def test_demo_is_deterministic():
    from dusty.sim import demo

    one, two = [], []
    assert demo.run(1, out=one.append) == 0
    assert demo.run(1, out=two.append) == 0
    assert one == two


def test_stations_stay_inside_their_topics_under_the_reference_acl():
    world = world_with().start()
    alpha = world.station("alpha").bus
    env = wire.Envelope.create("alpha", "friends", "Ann", "hi", int(world.clock()), int(world.clock()))
    for topic in ("dusty/v1/up/bravo/bridge/friends",       # another network's uplink
                  "dusty/v1/down/bravo/bridge/friends",     # a downlink (relay only)
                  "dusty/v1/notice/bravo",
                  "dusty/v1/status/bravo"):
        alpha.publish(topic, env.to_bytes())
    world.run_for(60)
    assert len(world.broker.denied) == 4
    assert world.station("bravo").core.counters["downlinks"] == 0
    assert tx_texts(world) == []
    assert world.broker.acl.allows("relay", "relay", "dusty/v1/down/bravo/bridge/friends", "write")
    assert not world.broker.acl.allows("viewer", "viewer", "dusty/v1/up/viewer/x", "write")


def test_loopback_forwarder_overwrites_origin_and_fans_out_to_other_members_only():
    fw = LoopbackForwarder({"friends": ["alpha", "bravo", "charlie"], "other": ["delta"]})
    env = wire.Envelope.create("zulu", "friends", "Ann", "hi", 1765100000, 1765100001)
    out = fw.on_message("dusty/v1/up/alpha/bridge/friends", env.to_bytes())
    assert [f.topic for f in out] == ["dusty/v1/down/bravo/bridge/friends",
                                      "dusty/v1/down/charlie/bridge/friends"]
    got = wire.from_json(out[0].payload, verify_ids=False)
    assert got.origin == "alpha" and got.id == env.id          # origin from the topic, id untouched
    assert all(f.qos == 1 and not f.retain for f in out)
    assert fw.on_message("dusty/v1/up/delta/bridge/other", env.to_bytes()) == []      # nobody else
    assert fw.on_message("dusty/v1/status/alpha", b'{"state":"online"}') == []
    assert fw.on_message("dusty/v1/up/alpha/bridge/friends", b"not json") == []
    assert fw.on_message("dusty/v1/up/alpha/chan/family", env.to_bytes()) == []
    assert fw.counters == {"forwarded": 1, "no_recipients": 1, "ignored": 2, "invalid": 1}
    assert fw.tick() == []


class RecordingForwarder:
    """A forwarder that uses every optional part of the seam: no ``subscriptions``
    attribute (so it gets the defaults, status included), ``on_message(topic, payload,
    retain=False)``, ``tick()``, ``next_wakeup()``, a ``last`` result, and notices among
    its publishes."""

    def __init__(self, world):
        self.world = world
        self.members = world.bridge_members()
        self.seen: list[tuple[str, bool]] = []
        self.ticks: list[float] = []
        self.last = None

    def on_message(self, topic, payload, retain=False):
        self.seen.append((topic, retain))
        t = topics.parse(topic)
        if t.kind != topics.UP_BRIDGE:
            return []
        if b"blocked" in payload:
            self.last = type("Last", (), {"result": "rejected", "reason": "test_policy"})()
            notice = wire.Notice("rejected", int(self.world.clock()), bridge=t.name, detail="test")
            return [Forward(topics.notice(t.network), notice.to_bytes())]
        return [Forward(topics.down_bridge(n, t.name), payload)
                for n in self.members[t.name] if n != t.network]

    def next_wakeup(self):
        return self.world.clock.start + 100.0 if not self.ticks else None

    def tick(self):
        self.ticks.append(self.world.now())
        return []


def test_forwarder_seam_takes_any_relay_core_with_on_message_and_tick():
    world = world_with(forwarder=RecordingForwarder)
    world.at(0, lambda: world.user("Ann").say("dusty", "through the seam"))
    world.at(30, lambda: world.user("Bob").say("dusty", "blocked by policy"))
    world.run_for(300)
    fw = world.forwarder
    assert DEFAULT_SUBSCRIPTIONS == (topics.ALL_UP_BRIDGE, topics.ALL_STATUS)
    assert ("dusty/v1/status/alpha", False) in fw.seen                # status reached it
    assert tx_texts(world) == ["[alpha] Ann: through the seam"]
    assert fw.ticks == [100.0]                                         # ticked at next_wakeup()
    assert world.station("bravo").core.notices["rejected"] == 1        # its notice reached bravo
    nf = world.timeline.of(tl.NOT_FORWARDED)
    assert len(nf) == 1 and nf[0].reason == "test_policy"
    assert world.timeline.of(tl.RELAY_NOTICE)[0].to == ("bravo",)
    assert world.timeline.of(tl.NOTICE, network="bravo")[0].reason == "rejected"


def test_a_forwarder_without_next_wakeup_is_ticked_every_minute():
    ticks = []

    class Quiet(LoopbackForwarder):
        def tick(self):
            ticks.append(world.now())
            return []

    world = world_with(forwarder=Quiet.for_world)
    world.run_for(300)
    assert ticks == [60.0, 120.0, 180.0, 240.0, 300.0]


def test_world_building_rules():
    world = SimWorld()
    alpha = world.add_mesh("alpha")
    with pytest.raises(ValueError):
        world.add_mesh("alpha")
    with pytest.raises(ValueError):
        world.add_mesh("relay")
    st1 = world.add_station(alpha)
    st2 = world.add_station(alpha, radio_name="BaseStation2")
    assert (st1.network, st2.network) == ("alpha", "alpha2")
    with pytest.raises(ValueError):
        world.add_station(alpha, "alpha", radio_name="Other")
    assert world.bridge_members() == {"friends": ["alpha", "alpha2"]}
    assert set(world.logins()) == {"alpha", "alpha2", "relay", "viewer"}
    world.start()
    with pytest.raises(RuntimeError):
        world.add_mesh("late")
    assert sorted(world.broker.connected_clients()) == ["alpha", "alpha2", "relay"]


def test_stuck_core_is_reported_not_spun_on():
    world = world_with().start()
    st = world.station("alpha")
    st.next_wakeup = lambda: world.clock.t           # never moves forward
    st.tick = lambda: None
    with pytest.raises(RuntimeError, match="stuck"):
        world.run_for(10)
