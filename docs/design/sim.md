# The simulator (owner: T4)

This page covers `dusty.sim`: simulated meshes for the public end-to-end tests,
for `dusty sim demo` (the first thing a new user runs) and for `dusty sim up`
(PLAN Phase 1b: a simulated mesh talking to a real station through a real relay).
It drives T2's real station code. It does not copy it.

```
src/dusty/sim/
  clock.py      VirtualClock (virtual time + callback queue), RealTimeScheduler, run_now
  air.py        SimAir: one mesh's air (delay, loss, repeaters, airtime per radio)
  radio.py      SimRadio: the Radio interface on a SimAir; also a handheld a person types on
  forwarder.py  the Forwarder seam, ForwarderAgent, LoopbackForwarder (demo only)
  world.py      SimWorld: meshes, stations (StationCore), users, InMemoryBroker + ACL, forwarder
  timeline.py   Event, Timeline, describe() (the printed lines)
  demo.py       `dusty sim demo`
  live.py       `dusty sim up`: LiveSim (one mesh + T2's Station runner on real time)
  control.py    the unix-socket control channel for `dusty sim say|down`
src/dusty/commands/sim.py   the CLI
tests/sim/                  cases, air/radio, world, demo, live (in-memory), live (podman)
mk/sim.mk                   make sim-demo | test-sim | test-sim-integration
```

## 1. SimWorld

```python
from dusty.sim import SimWorld

world = SimWorld(seed=1)                        # forwarder=LoopbackForwarder.for_world
alpha = world.add_mesh("alpha")                 # sf, bw, cr, freq, delay_s, loss, repeaters
bravo = world.add_mesh("bravo")
world.add_station(alpha)                        # network "alpha", radio "BaseStation", bridge friends/#dusty
world.add_station(bravo)
ann = world.add_user(alpha, "Ann")              # a handheld (SimRadio) named Ann
world.at(0, lambda: ann.say("dusty", "hello"))  # t in simulated seconds from the start
world.run_for(60)
world.transmissions("bravo")                    # [Event(kind="tx", text="[alpha] Ann: hello", ...)]
```

What it builds:

* **Meshes.** Each mesh has a `SimAir` (section 2) and its settings (`MeshSettings`:
  freq, bw, sf, cr). Every radio on a mesh uses the same settings.
* **Stations.** `add_station(mesh, network=None, *, radio_name, bridges, views, limits,
  transmit, channels, echo_own, rng, config)` builds a `StationConfig` with
  `config.from_dict` (so the station validates it), or takes a whole `config`. The
  network name defaults to the mesh name, then `<mesh>2`, `<mesh>3`, and so on, for
  the overlap case. Each station is a real `StationCore`
  (`now_fn` = the virtual clock, `MemoryStore`, `rng` derived from the seed). It uses a
  `SimRadio` with `role="station"`, and an `InMemoryBus` client whose login is the
  network name.
* **Broker.** One `InMemoryBroker(acl=contracts_dir()/"relay"/"acl", users=...)` with a
  login per station network, plus `relay` and `viewer`. The reference ACL is
  enforced, so a station cannot publish outside its own topics (`broker.denied`
  records the attempt).
* **Forwarder.** `forwarder(world)` is called once, at `start()`, after every station
  is added. It is logged in as `relay` through a `ForwarderAgent` (section 4).

The station wiring does what T2's runner does, synchronously:

* `set_will(core.will())`, subscribing to `core.subscriptions()`, and `on_connect`
  calling `core.on_connected()`;
* radio events go to `on_heard` and `on_telemetry`;
* `Publish` goes to `bus.publish`, and a refused publish goes to `on_publish_failed`;
* `Transmit` goes to `radio.send_channel`, then `on_sent`;
* `RequestReadings` goes to `radio.request_readings`, then `on_readings`.

The `Radio` interface is async. The world steps `SimRadio`'s coroutines with
`run_now`, which needs no event loop and raises `SuspendedError` if one of them ever
really waits.

### The clock and the run loop

`run_until(t)` repeats until the next due item is after `t`:

1. Find the earliest of the next queued callback (packet arrivals, repeater
   re-floods, scripted actions, the forwarder's minute tick) and every station's
   `core.next_wakeup()` (plus the forwarder's `next_wakeup()` if it has one).
2. Move the clock there.
3. Run the callback, or `tick()` every station that is due. **At a shared instant,
   callbacks go first**, so a radio hears a packet before its station decides to send.

T2's clock contract (`next_wakeup()` always moves forward after a `tick()` at that
time) means the loop never spins. If 100,000 steps pass without time moving, it
raises `RuntimeError("simulation stuck ...")` instead of hanging.

Three simulated hours of rate limiting, with three meshes and 280 messages, take
about 60 ms.

### Determinism

The clock starts at `T0 = 1765100000`. Every random source is
`random.Random(f"{seed}:<part>")`: the air's loss draws per mesh, and each station's
`rng` (which the station core keeps for callers; its transmit wait is a hash, not a
random draw). String seeds hash the same way on every machine. All of a packet's draws
happen when it is sent, in a fixed order. Ties in the callback queue run in the
order they were scheduled. The result is that the same seed gives the same timeline
and the same broker log (`test_same_seed_same_timeline`).

### The timeline

Every part records `Event`s into `world.timeline`. Fields: `t`, `where` (a mesh, or
`relay`), `kind`, `who`, `text`, `sender`, `channel`, `to`, `network`, `origin`,
`bridge`, `reason`, `airtime` and `detail`.

| Kind | Recorded by | Meaning |
|---|---|---|
| `say`, `direct`, `tx` | air | a handheld sent on a channel, a handheld sent a DM, a station transmitted |
| `heard`, `missed`, `direct_heard`, `repeat` | air | who decoded a packet (per wave, `reason` = repeater), who never got it, the DM's addressee, a re-flood |
| `up`, `view`, `kept`, `drop_up` | station | sent up on a bridge topic, view-only, kept home (not bridged), not sent up (`reason` = the core's drop reason) |
| `down`, `drop_down`, `notice`, `status` | station | downlink queued (`detail` = the wait), downlink dropped (`reason`), relay notice, online/offline |
| `forward`, `not_forwarded`, `relay_notice` | relay | forwarded to `to`, went nowhere (`reason`), a notice the forwarder sent |

The station events come from the core's public hooks, never its counters or private
state:

* `drop_up` and `drop_down` from `StationCore.on_drop`, which names the message
  (`Drop(direction, reason, id, ckey, origin, bridge, channel, sender, text, detail)`);
* `down` when the downlink is in `core.queued()` after the call and was not dropped
  (`detail` = its `not_before` minus now);
* `kept` when a heard message caused no action and no drop;
* `notice` from the notice the station received on the bus.

`describe(event, start)` prints one friendly line.

## 2. SimAir

A transmission from a `SimRadio`:

1. **Airtime.** It occupies the air for
   `airtime.time_on_air(group_text_packet_len(radio name, text, path_len), sf, bw, cr,
   preamble=meshcore_preamble(sf))`. These are the transmitting radio's own
   settings, and the same function the station uses for its budget. The time is
   added to `air.airtime[radio name]`, and `air.tx_count` counts the packet.
   (`test_case08...` checks that SimAir's sum equals the core's `airtime_used_s`.)
2. **First wave.** Each radio that can decode it decodes it `delay_s` (default
   0.05 s) after the transmission ends, unless it is lost (`loss`, drawn per
   receiver). A radio can decode a channel message when it has that channel,
   matched as in `match_channel`. Only the addressee decodes a direct message.
3. **Repeaters.** Each of `repeaters` repeaters (`Repeater1` ...) that heard the
   original re-floods it once, one after another. A re-flood is one path byte
   longer, is charged to that repeater, and gives the radios that missed the packet
   another chance (`path_len` 1).
4. **Never twice.** A radio decodes a packet at most once, and never its own.
   MeshCore keeps a table of packets it has seen, its own included [A]. The exception
   is `echo_own=True`, which models a companion that reports its own sends back;
   T2's own-transmission guard must then catch them (`test_case01[repeaters-and-echo]`).
5. **DM size.** Direct messages use an approximate packet length [A]: the group-text
   layout without `Name: `.

There are no collisions and no listen-before-talk. Two simultaneous transmissions
both get through. Case 6 below is where that matters.

## 3. SimRadio

`SimRadio(air, name, *, role="handheld"|"station", channels=("Public","dusty","Family"),
network="", echo_own=False, readings=None, firmware="sim")`.

* **The `Radio` protocol.** It implements the frozen protocol: `start`, `stop`,
  `send_channel` (with the `not_started`, `no_such_channel`, `too_long` and
  `fail_reason` results, and `tx_count_before/after`), `info`, `channels` and
  `request_readings`. It also has `connected` (always True), which the `Station`
  runner polls.
* **Receiving.** A decoded channel message is parsed with
  `wire.parse_channel_text("Name: text")`, as `MeshcoreRadio` does. It is kept in
  `heard` and, once started, passed to `on_event`.
* **Direct messages.** They go to `direct` and never become an event: the interface
  has no DMs.
* **Handheld use.** `say(channel, text)` and `dm(to, text)` are the person typing.
  Texts must fit one packet (`wire.on_air_budget(name)`). Names are 1–32 characters,
  with no `: ` and no control characters.

## 4. The forwarder seam

```python
class Forwarder(Protocol):
    def on_message(self, topic: str, payload: bytes, retain: bool = False) -> list[Any]: ...
    def tick(self) -> list[Any]: ...
    # optional: subscriptions: Sequence[str]   (default DEFAULT_SUBSCRIPTIONS)
    # optional: next_wakeup() -> float | None   (default: tick every 60 simulated seconds)
    # optional: last.result / last.reason       (shown on `not_forwarded` events)
```

* **What `on_message` returns.** Objects with `topic`, `payload`, `retain` and `qos`,
  which `ForwarderAgent` publishes as the `relay` login.
* **Default subscriptions.** `DEFAULT_SUBSCRIPTIONS = (ALL_UP_BRIDGE, ALL_STATUS)`,
  the private relay's set.
* **Threading.** `ForwarderAgent` is thread-safe, so the same agent runs a forwarder
  on an `MqttBus` against a real broker (`test_two_sim_meshes_talk_through_the_loopback_forwarder_on_a_real_broker`).

A relay core plugs into this seam with `on_message` and `tick`. The world hands a
forwarder factory:

* `w.clock` (call it for the virtual time);
* `w.bridge_members()` (bridge to networks, in the order the stations were added);
* `w.broker`, `w.logins()`, `w.station(net)` and `w.timeline`.

Relay notices reach the stations' `on_notice` (counted in `core.notices`) and show
on the timeline as `relay_notice` and `notice`. `test_world.py`'s `RecordingForwarder`
uses every optional part of the seam.

**`LoopbackForwarder` is a demo forwarder, not a relay.** Its whole job:

* It subscribes to `dusty/v1/up/+/bridge/+` as `relay`.
* It overwrites `origin` with the topic's network (`env.with_origin`, keeping the
  id).
* It publishes the envelope to `dusty/v1/down/<other>/bridge/<b>` for every other
  network in `members[b]`, with qos 1 and no retain.

MQTT cannot tell a client who subscribes to what, so `members` is given
explicitly; `SimWorld` derives it from the stations' `[[bridge]]` sections.

Compared with interfaces.md §12 steps 3–6, it does less:

* It does not reject a forged origin. The receiving station's id check drops it as
  `invalid` instead (`test_forged_origin_is_overwritten...`).
* It has no membership policy, no dedup, no overlap detection, no rate limit and no
  notices. The brief asked for exactly this ("does nothing else").

It has no CLI, so it cannot be deployed by accident.

## 5. Cases (PLAN §5.3) in `tests/sim/test_cases.py`

| Case | Test | Covered here |
|---|---|---|
| 1 | `test_case01_alpha_message_on_bravo_air_once_formatted[plain, repeaters-and-echo]` | yes |
| 2 | `test_case02_reply_returns_once_and_nothing_echoes_back` | yes |
| 3 | `test_case03_three_meshes_one_message_exactly_two_transmissions` | yes |
| 4 | `test_case04_non_bridged_channel_and_direct_message_never_reach_bridge_topics[family-local, family-view-only]` | yes |
| 5 | `test_case05_hand_typed_marker_is_not_sent_up` (T2 also tests it at station level) | yes |
| 6 | `test_case06_uplink_...` (10 seeds), `test_case06_downlink_echo_rule_...[alpha, alpha2]`, `test_case06_before_the_relay_knows_the_overlap_...[16, 100]` (400 texts each) | station-side half; see below |
| 7 | `test_case07_100_uplinks_in_a_minute_burst_4_then_12_per_hour_at_each_receiver` | station-side half |
| 8 | `test_case08_airtime_cap_bites_before_the_count_limit_at_sf12` | yes |
| 10 | `test_case10_station_offline_ten_minutes_no_burst_when_it_returns` | yes |
| 14 | `test_case14_transmit_false_uplinks_flow_zero_transmissions` | yes |
| 9, 11, 12, 13; the relay halves of 6 (overlap notices and memory) and 7 (relay uplink cap) | the private relay repository, with its relay core in this seam | there |
| 15, 16 | `tests/station/test_cases.py` (single station, T2) | T2 |

**Case 6.** There are two stations, `alpha` and `alpha2`, on one mesh.

* **Uplink direction: always clean.** Both stations hear Ann and both send her line
  up. Bravo transmits it once: its second copy has the same `ckey` and is dropped as
  `duplicate`. Each alpha station drops the other's copy as `overlap`, because it
  heard the original on its own air.
* **Downlink direction, before the relay knows the two networks overlap.** Both
  alpha stations get bravo's line at the same instant. Each waits `tx_delay_s` plus
  its transmit slot (`dusty.station.transmit_slot`, station.md §3): the 1 s jitter
  window is cut into slots more than one line's airtime + 0.25 s apart, and each
  station picks one with `sha256(network|id)`. If the slots differ, the later station
  hears the earlier one's line during its wait and drops its copy as `overlap`. If
  they are the same, both transmit at the same moment.
* **Measured duplicate rate** (400 runs, a different text per run, SF7/BW62.5):

  | Text | Random jitter (before) | Slots (now) | Expected |
  |---|---|---|---|
  | 16 bytes | 193 / 400 | 200 / 400 | 1 in 2 (2 slots) |
  | 100 bytes | 310 / 400 | 191 / 400 | 1 in 2 (2 slots) |

  (Slots measured with MeshCore's real 32-symbol preamble at SF7; the random-jitter
  column was measured with the 16 symbols dusty used to assume, which gave a short
  line 3 slots.)

  `test_case06_before_the_relay_knows_the_overlap_...` checks, run by run, that a
  duplicate happens exactly when both stations' slots are the same.
* **v1 accepts this.** v1 supports one base station per mesh. The relay forwards to
  every other member of the bridge, so the race above is what two stations in one
  mesh get, and an occasional double transmission is accepted. The private relay
  has an overlap memory that sends a downlink to only one network of an overlapping
  pair (zero duplicates in 400 runs in its tests), but it is off by default
  (interfaces.md §12). The demo forwarder has no such memory.
* **Slow settings.** When one line takes longer than the window (SF9 and slower at
  BW62.5), there is a single slot, and both stations usually transmit.

**Case 7.** The demo forwarder has no cap, so all 280 uplinks reach both receivers.
Each receiver transmits:

* exactly 4 in the first minute;
* at most 16 in the first hour, and 11–13 in each later hour;
* never less than 5 s apart.

## 6. `dusty sim demo`

* **The scenario.** Two meshes, `alpha` (Ann, Cat) and `bravo` (Bob, Dee), each with
  a `BaseStation` that bridges `#dusty` as `friends`. `#Family` is a channel that
  both meshes have and nobody bridges (it is not a `[[view]]` either).
* **The script** (`demo.SCRIPT`):
  1. Ann's message crosses to bravo.
  2. Bob's reply comes back.
  3. Cat's `#Family` line stays home.
  4. Ann's direct message to Cat reaches only Cat.
  5. Cat's hand-typed `[bravo] Bob: ...` is not sent up (the marker).
  6. Dee's message crosses.
* **Output.** It prints a header, the timeline, and a summary: what crossed and who
  heard it, what stayed home and why, and the relayed airtime against the hourly
  budget.
* **Self-check.** It exits 1 and prints `PROBLEM:` if a line went out twice on a
  mesh, or if a message that must stay home crossed.
* **Flags.** `--seed`, `--loss` and `--repeaters`. The station's INFO logs are
  silenced unless `dusty -v`.
* **Speed.** It finishes in milliseconds.

## 7. `dusty sim up | say | down`

```sh
DUSTY_SIM_TOKEN=<bravo's secret> dusty sim up --network bravo --relay 127.0.0.1:18883 --transport tcp --no-tls
dusty sim say bravo "hello from bravo" --sender Bob      # another terminal
dusty sim down --network bravo                          # or Ctrl-C
```

### What `sim up` runs

`dusty sim up` runs `LiveSim` in the foreground:

* one `SimAir` scheduled on the asyncio loop (`RealTimeScheduler`);
* T2's real `Station` runner on a station `SimRadio`;
* an `MqttBus` logged in as the network.

The bus is wrapped in a `TapBus` and the radio in a `TapRadio`, so the timeline can
show uplinks, downlinks, notices and messages that stay home. Drops come from the
core's `on_drop` hook, which names the message. The mesh has the
channels `Public`, the bridged channel, and `Family` (a local channel for trying a
non-bridged message). The store is a `MemoryStore` and there is no state file, so a
simulated mesh leaves nothing behind.

### Flags

| Flag | Meaning |
|---|---|
| `--network`, `--relay HOST[:PORT]` | Network and relay. Both may come from a join token instead; given together with a token, they must agree with it. |
| `--token` | A `dusty1:` join token or the bare secret. The default is `$DUSTY_SIM_TOKEN`, which keeps it out of `ps`. Errors never echo it. |
| `--transport websockets\|tcp` | Default `websockets`, as `dusty relay join`. |
| `--no-tls`, `--ca-file`, `--ws-path` | Connection details, as `dusty relay join`. |
| `--bridge`, `--channel` | Default `friends` and `dusty`. |
| `--radio-name` | Default `BaseStation`. |

A local stack's plain MQTT port (`127.0.0.1:18883`) needs `--transport tcp
--no-tls`. `sim up` prints that hint when it sees a loopback host with the
WebSocket/TLS defaults.

### Control protocol

`<state dir>/sim/<network>.sock` is a unix socket:

* The socket is mode 0600 (created under `umask 0177`) inside a 0700 directory.
* Its path must fit in 100 bytes. Otherwise `sim up` says to shorten
  `DUSTY_STATE_DIR`.
* At start, a socket that answers `ping` means a live `sim up`, and the second one
  is refused. A socket that does not answer is stale and is replaced.
* `sim up` removes the socket on exit.

Each connection carries one JSON object per line: one request, then one answer.
Every request has `"v": 1`. An answer is `{"ok": true, ...}` or
`{"ok": false, "error": "..."}`.

| `cmd` | Request fields | Answer fields |
|---|---|---|
| `ping` | | `network`, `pid`, `radio` |
| `say` | `text`; `sender` (default `SimUser`); `channel` (default: the bridged channel) | `network`, `sender`, `channel`, `airtime_s` |
| `status` | | `network`, `pid`, `radio`, `bus_connected`, `radio_state`, `channels`, `users`, `counters`, `drops_up`, `drops_down`, `notices`, `station_sent` (on-air lines), `airtime_s` (per radio), `heard` (per user, last 20 screen lines) |
| `stop` | | `network`; then `sim up` shuts down cleanly (offline status, bus closed) |

How `say` behaves:

* A handheld named `sender` is created the first time that name is used.
* The base station's own name is refused, because the station ignores its own name.
* Bad names, unknown channels and texts too long for one packet are refused with a
  message.

### Exit codes

* `dusty sim say`: 0 when sent; 1 when nothing is running for that network, or the
  sim refused (with the reason).
* `dusty sim down [--network N]`:
  * stops one, or every running sim when no network is given;
  * waits up to 15 s for each socket to disappear;
  * removes stale sockets;
  * exits 1 only if the named network was not running.

## 8. What the station core gives the simulator

Everything the world needs is public; it reads no private attribute and diffs no
counter:

* `on_drop` (a callback with a `Drop` that names the message) for every drop;
* `queued()` (read-only `QueuedDownlink` views) for the wait of a queued downlink;
* `on_publish_failed` returns `[]` like every other event method;
* the clock contract: `next_wakeup()` never spun in any test, and running the core
  on a virtual clock needed nothing else.
