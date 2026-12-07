# The base station (owner: T2)

This page covers `dusty.station`, the MeshCore radio adapter and the `dusty station`,
`dusty relay` and `dusty watch` commands. It is written for T4 (the simulator), which
runs the same `StationCore` on a virtual clock, and for anyone changing the station.
The rules come from PLAN §3.5–3.7 and `docs/design/interfaces.md` §11.

```
src/dusty/station/
  core.py      StationCore: the policy. Pure, clock-injected, synchronous.
  actions.py   Publish, Transmit, RequestReadings: what the core asks for.
  limits.py    TokenBucket, AirtimeWindow.
  store.py     TxStore protocol; MemoryStore (simulator), SqliteStore (real runs).
  lines.py     lines.toml uplink patterns (camera lines are view-only).
  runner.py    Station: wires the core to a Radio and a Bus on real time; LocalBus.
  state.py     the state file that `station status` and `relay status` read.
  admin.py     config edits, serial listing, systemd unit text, status reports.
src/dusty/radio/meshcore.py   MeshcoreRadio: the Radio interface over meshcore 2.3.8.
src/dusty/commands/{station,relay,watch}.py
tests/station/                unit, runner, adapter, CLI and integration tests
```

## 1. StationCore

```python
from dusty.station import StationCore, MemoryStore, Publish, Transmit, RequestReadings

core = StationCore(cfg, radio_info, now_fn, store=MemoryStore(), rng=random.Random(seed))
```

| Argument | Meaning |
|---|---|
| `config` | a validated `dusty.config.StationConfig` |
| `radio_info` | the radio's `RadioInfo`, or `None` until the radio is up (then call `on_radio(True, info)`) |
| `now_fn` | `() -> float`, unix seconds. The core never reads the wall clock. |
| `store` | a `TxStore` (default `MemoryStore()`); the core restores its limits from it at start |
| `rng` | kept for callers; the transmit wait no longer uses it (it is a hash, §3) |
| `camera_patterns` | compiled regexes; default the contract's `lines.toml` `uplink.*.pattern` |
| `on_drop` | `(Drop) -> None`, called for every dropped message (also a settable attribute, for a core a runner built) |

The core does no I/O, starts no tasks and does not sleep. The one exception is logging
to the `dusty.station` logger (INFO for transmissions and radio changes, DEBUG for
each drop). Every method returns a list of actions, which the caller carries out in
order.

### Inputs

| Method | When | Returns |
|---|---|---|
| `on_heard(msg: ChannelMessage)` | the radio heard a channel message | 0 or 1 `Publish` |
| `on_telemetry(reading)` | the radio pushed telemetry (only `[[sensor]]` nodes are published) | 0 or 1 `Publish` |
| `on_readings(node, reading or None)` | the answer to a `RequestReadings` | 0 or 1 `Publish` |
| `on_bus_message(topic, payload)` | anything on `subscriptions()`; routes to the two below | `[]` |
| `on_downlink(topic, payload)` | an envelope on `down/<net>/bridge/<b>`: validated and queued, never sent directly | `[]` |
| `on_notice(topic, payload)` | a relay notice: counted by kind, kept in `last_notices` (last 20) | `[]` |
| `on_sent(tx, SendResult)` | the radio's answer to a `Transmit`; failures are counted as `send_<reason>` and not retried | `[]` |
| `on_connected()` | the bus (re)connected | `Publish` of the retained online status |
| `on_radio(up, info=None)` | the radio came up or went down; going down drops the queue (`radio_down`) | a status `Publish` if the state changed |
| `on_publish_failed(publish)` | the bus refused a publish | `[]` (counts `not_connected`; reports a `Drop`) |
| `shutdown()` | before a clean close | `Publish` of the retained offline status |
| `tick()` | at or after `next_wakeup()` | due `Transmit`s and `RequestReadings` |

Wiring helpers: `subscriptions()` returns `topics.station_subscriptions(net)`, and
`will()` returns `(topic, payload)` for `bus.set_will(..., retain=True, qos=1)`.

Read-only state: `counters`, `drops_up`, `drops_down` and `notices` (all `Counter`),
`last_notices`, `queue_length`, `queued()`, `radio_state` (`unknown`, `up` or
`down`), and `snapshot()` (JSON-able; this is the body of the state file).

`queued()` returns the transmit queue, oldest first, as frozen views:
`QueuedDownlink(envelope, bridge, channel, line, airtime_s, received_at, not_before,
expires_at, blocked_by)`, with `id` and `ckey` properties.

**Drops.** Every drop is counted in `drops_up` or `drops_down` and, if `on_drop` is
set, reported as `Drop(direction, reason, id, ckey, origin, bridge, channel, sender,
text, detail)`. `direction` is `up` (heard, not sent up) or `down` (from the relay,
not transmitted); fields the core does not know are `""` (an uplink drop has no id
unless an envelope was built). A callback that raises is logged and ignored. The
simulator builds its timeline from this hook.

### Actions

```python
Publish(topic, payload: bytes, retain=False, qos=0)
Transmit(channel, text, not_before, id, ckey, bridge, origin, airtime_s)
RequestReadings(node, password_env="")
```

* `Publish`: the core checks every topic with `topics.station_may_publish(net, topic)`
  and raises `RuntimeError` otherwise. Uplinks and status use qos 1. Status is retained.
* `Transmit.text` is the finished on-air line, already truncated. `not_before <= now`
  when `tick()` returns it, so send it at once. The core has already taken the
  token, added the airtime and recorded the id in the store *before* it returns the
  action. A send that fails afterwards is not refunded (PLAN: never more than the limit).
* `RequestReadings`: ask the node for telemetry and later call `on_readings`. The
  core does not poll the same node again until it gets the answer.

### The clock contract (`next_wakeup`)

`next_wakeup()` returns the absolute time at which `tick()` next has work to do, or
`None`. A runner may tick more often, but it must tick no later than that time. The
returned value always moves forward after a `tick()` at that time, so a simulator
loop never spins:

```python
while True:
    wake = core.next_wakeup()
    if wake is None or wake > horizon:
        break
    clock.t = max(clock.t, wake)
    for action in core.tick():
        ...   # Transmit -> SimAir, then core.on_sent(tx, SendResult(True, ...))
```

`tests/station/kit.py::drain` is this loop, and `test_next_wakeup_never_spins` checks it.

## 2. Uplink (heard on air → relay)

The checks run in this order, and each one ends the processing of a message:

1. The channel is neither a `[[bridge]]` nor a `[[view]]` channel: count `kept_home`.
2. **Own transmission** → drop `own_tx`. This is `sender == radio name`, or the text is one of the
   last `own_tx_memory` (200) strings we transmitted within `own_tx_ttl_s` (600 s).
3. A view channel → publish a `ViewMessage` to `up/<net>/chan/<slug>`.
4. **Marker** (`wire.has_marker`) → drop `marker`. The line is also remembered as an
   *echo* for the overlap check (§3).
5. The `ckey` is remembered with the time (overlap record).
6. **Camera line** (any `lines.toml` uplink pattern) → published view-only on the
   bridge channel's `chan` topic and counted as `camera_line`; it never reaches the bridge.
7. `Envelope.create(net, bridge, sender, text, sender_timestamp, int(heard_at), path_len or 0)`.
   If that raises `WireError` → drop `invalid`.
8. **Heard dedup**: an LRU of `heard_dedup_size` (1000) ids → drop `duplicate`.
9. Publish to `up/<net>/bridge/<b>` with qos 1, and count `up_bridge`.

Direct messages never reach the core. The frozen `Radio` interface has no DM event,
and `MeshcoreRadio` never subscribes to `CONTACT_MSG_RECV`. So they are never
published and never relayed (see §9, deviation 1).

## 3. Downlink (relay → air)

`on_downlink` runs these checks in order:

| # | Check | Drop reason |
|---|---|---|
| 1 | topic parses, is ours, payload is a valid envelope (id and ckey verified), payload bridge == topic bridge | `invalid` |
| 2 | the bridge is configured | `unknown_bridge` |
| 3 | `[relay] transmit = true` | `transmit_off` |
| 4 | `origin != our network` | `own_origin` |
| 5 | `now - heard_at <= max_age_s` (120) | `stale` |
| 6 | the radio is up | `radio_down` |
| 7 | id not in the store within `downlink_dedup_s` (3600) and not queued | `duplicate` |
| 8 | ckey not sent within `overlap_window_s` and not queued (same content via another origin) | `duplicate` |
| 9 | not heard on our air (below) | `overlap` |
| 10 | it can go out before it expires (limits below) | `rate_limited`, `airtime` or `stale` |
| 11 | the queue has room (`queue_max` 10); otherwise the **oldest** is dropped | `queue_full` (the oldest) |

A queued item gets `not_before = now + tx_delay_s + transmit_slot(network, id,
airtime_s, tx_jitter_s)` (2–3 s with the defaults).

**Transmit slots.** Two base stations on one mesh get the same downlink at about the
same moment. The overlap rule below lets the later one drop its copy, but only if it
has heard the earlier one's line before its own wait ends, so their transmit times
must differ by more than one line's airtime. `transmit_slot` (`dusty.station`)
therefore cuts the `tx_jitter_s` window into slots:

* the spacing is at least `airtime_s + SLOT_MARGIN_S` (0.25 s, for the air delay, the
  companion reporting what it heard, and estimate error), rounded up to 0.05 s so
  stations with slightly different radio names agree on it;
* the `K = floor(tx_jitter_s / spacing) + 1` slots are spread evenly over
  `[0, tx_jitter_s]`;
* the station picks slot `sha256(f"{network}|{id}") mod K`.

The slot is deterministic: a redelivery, a restart or another process gets the same
one, and no random draw is involved. Two stations collide only when they pick the
same slot: about 1 in 2 at SF7/BW62.5 for short and 100-byte lines alike (two
slots fit the 1 s window), against about 1 in 2 and 3 in 4 with the old random
jitter (measured in the simulator, docs/design/sim.md §5). A line longer than the window (SF9 and slower
at BW62.5) leaves one slot, so two stations on one mesh then usually both transmit.
v1 supports one base station per mesh and accepts that occasional double
transmission. The relay's overlap memory, which would send a downlink to only one
network of an overlapping pair, is off by default (interfaces.md §12).
The defaults and limits of PLAN §3.7 are unchanged.
It expires at `min(heard_at, now) + max_age_s`, so an origin clock that runs ahead
cannot keep an item alive. At each `tick()`:

* Expired items are dropped with the limit that held them back last (`rate_limited`
  or `airtime`), or with `stale`.
* Due items are checked for overlap again, because another station on our mesh may
  have sent the line during our wait.
* An item goes out when `max(limits ready, not_before) <= now` and the radio is up.
* An item that can no longer go out before it expires is dropped at once, not held.

**Overlap.** A downlink is dropped as `overlap` in two cases:

* its `ckey` was heard on our air within `overlap_window_s` (600 s); this is the
  original message, heard directly;
* another station's relayed line heard on our air is the same on-air string:
  `same_on_air(a, b)`. That means equal strings, or the truncated one (ending in `..`)
  is a prefix of the other, with a stem of at least 16 characters. This covers a
  second base station on the same mesh, whose longer name gives it a shorter
  truncation.

**Limits** (PLAN §3.7):

* The token bucket is **per bridge**: `tx_burst` (4) tokens, refilled at
  `tx_per_hour` (12/h), continuously from start.
* `tx_min_interval_s` (5 s) between any two transmissions applies **radio-wide**.
* The airtime window is **radio-wide**: the sum of `time_on_air` over a rolling hour
  must stay within `airtime_pct` (1 %, so 36 s). The cost of a line is
  `airtime.time_on_air(group_text_packet_len(radio name, line), sf, bw, cr,
  preamble=meshcore_preamble(sf))`, using the radio's own settings from
  `RadioInfo`. At SF12/BW62.5 a full 130-byte line takes about 12.7 s, so the third
  line in an hour hits the airtime cap while tokens are left
  (`test_airtime_cap_bites_before_the_count_limit_at_sf12`).
* At construction the core replays the store's last hour into the buckets, the
  airtime window and the last-transmit time. A restart gives no fresh burst
  (`test_limits_survive_a_restart`).
* The line is `wire.format_on_air(env, min(max_on_air_bytes, on_air_budget(radio name)))`.

## 4. Counters and drop reasons

`counters`:

| Key | Meaning |
|---|---|
| `heard` | channel messages from the radio |
| `kept_home` | heard on a channel that is neither bridged nor viewed |
| `up_bridge`, `up_chan`, `up_sensor` | publishes by kind |
| `camera_line` | camera lines sent view-only instead of bridged |
| `telemetry_kept_home` | pushed telemetry from a node not in `[[sensor]]` |
| `sensor_silent`, `sensor_empty`, `sensor_skipped` | no answer; an answer with no readings; a poll skipped while the radio was down |
| `downlinks` | messages on our down topic |
| `queued`, `released`, `transmitted` | queued; handed to the radio; confirmed by the radio |
| `bus_connects`, `bus_ignored` | bus (re)connects; messages that are neither a downlink nor a notice |
| `notice_invalid` | notices that did not parse |
| `status_not_sent` | status publishes the bus refused |

`drops_up`: `own_tx`, `marker`, `duplicate`, `invalid`, `not_connected`.

`drops_down`: `invalid`, `unknown_bridge`, `transmit_off`, `own_origin`, `stale`,
`radio_down`, `duplicate`, `overlap`, `queue_full`, `rate_limited`, `airtime`, and
`send_<reason>` for radio failures (`send_radio_error`, `send_timeout`, ...).

`notices`: the relay's notice kinds (`overlap`, `rate_limited`, `rejected`, `info`).

## 5. The store

```python
class TxStore(Protocol):
    def record(self, rec: TxRecord) -> None: ...          # TxRecord(id, ckey, bridge, at, airtime_s)
    def has_id(self, id: str, since: float) -> bool: ...
    def has_ckey(self, ckey: str, since: float) -> bool: ...
    def since(self, since: float) -> list[TxRecord]: ...  # oldest first
    def prune(self, before: float) -> int: ...
    def close(self) -> None: ...
```

`MemoryStore` serves the simulator and the tests. `SqliteStore(path)` serves real
runs (`cfg.db_path` = `<state dir>/station-<net>.db`). It has a single table,
`transmitted(id, ckey, bridge, at, airtime_s)`, and stores **no message text**. The
core prunes records older than the longest window every 10 minutes.
`store.read_recent(path, since)` opens the file read-only, for `status`.

## 6. The runner (`Station`)

```python
station = Station(cfg, radio, bus=None, store=None, clock=time.time, rng=None,
                  state_file=None, ...)          # bus=None: LocalBus (publishes are only logged)
await station.run(stop_event)                    # or: await station.stop()
```

* A single asyncio queue carries every input to the core:
  * bus callbacks, handed over from paho's thread with `call_soon_threadsafe`;
  * radio events;
  * the radio's up/down state;
  * sensor answers.
  The main loop waits for the next input, or until `next_wakeup()`, capped at
  `max_idle_s`. Then it hands the input to the core, ticks, and executes the actions.
* Bus: `set_will` and the subscriptions are set up before `connect()`, which runs in a
  thread. `on_connect` posts `connected`, so the online status is republished after
  every reconnect. Sessions are clean.
* The radio keeper:
  * starts the radio, retrying every `radio_retry_s`;
  * polls `radio.connected` (if present) every `health_every_s`;
  * tells the core about up/down changes;
  * restarts the radio after `radio_restart_after_s` of downtime.
* `Transmit` runs `send_channel` under `send_timeout_s`. A timeout becomes
  `SendResult(False, "timeout")` and an exception becomes `radio_error`.
* The state file `<state dir>/station-<net>.state.json` holds `snapshot()` plus
  `running`, `pid`, `updated_at` and `bus`. It is written atomically every 5 s and
  once more with `running: false` on a clean stop. `is_live()` treats a state older
  than 60 s as dead.
* Shutdown:
  * cancels tasks;
  * publishes the offline status if connected;
  * closes the bus, which sends no will on a clean close;
  * stops the radio and writes the final state;
  * closes the store.

## 7. MeshcoreRadio

`MeshcoreRadio(serial_port, baudrate=115200, clock=time.time, mc=None, mc_factory=None)`
implements `dusty.radio.base.Radio`. Importing `dusty.radio` or `dusty.station` does
not import meshcore. The port opens only in `start()`, through
`MeshCore.create_serial(port, baudrate=..., auto_reconnect=True,
max_reconnect_attempts=RECONNECT_ATTEMPTS)`. Tests pass `mc=` (a fake), and
`tests/station/conftest.py` makes every serial entry point raise.

* `start()`:
  * reads `DEVICE_INFO` (`max_channels`, firmware `ver`);
  * runs appstart if `self_info` is empty;
  * probes `get_channel(i)` for every `i < max_channels`, keeping named slots;
  * subscribes to `CHANNEL_MSG_RECV` and `CONNECTED`/`DISCONNECTED`;
  * starts auto message fetching.
  A `CONNECTED` event with `reconnected: true` reloads the channels.
* `send_channel(name, text)` runs under a lock:
  * the name is matched case-insensitively, with or without `#`; an unknown name
    reloads the channels once, then answers `no_such_channel`;
  * a text over 130 bytes answers `too_long`;
  * the send is `get_stats_packets()` (`sent`), `send_chan_msg(idx, text,
    timestamp=int(clock()))`, `get_stats_packets()` again;
  * `ERROR` with reason `timeout`/`no_event_received` becomes `timeout`, anything else
    `radio_error`.
* `info()` comes from `mc.self_info`. `connected` is `mc.is_connected`.
* `request_readings(node, password)`: `ensure_contacts`, `get_contact_by_name`, an
  optional `send_login_sync` (which must return `LOGIN_SUCCESS`), then
  `req_telemetry_sync`. The answer is the LPP list.

MeshCore facts this relies on, read from the meshcore 2.3.8 source (paths under
`site-packages/meshcore/`). `tests/station/test_meshcore_radio.py` pins these shapes
with a fake `MeshCore` object.

| Fact | Where |
|---|---|
| `create_serial` returns `None` when the appstart gets no answer | `meshcore.py:133-139` |
| `_on_reconnect` sends appstart again; `SELF_INFO` is tracked into `mc.self_info` | `meshcore.py:184-191`, `315-325` |
| auto-reconnect retries with a flat 1 s delay up to `max_reconnect_attempts`, emits `CONNECTED` with `reconnected: True`, and only emits `DISCONNECTED` (`reconnect_failed`) after giving up | `connection_manager.py:99-167` |
| `get_channel` → `CHANNEL_INFO` or `ERROR`; `send_device_query` → `DEVICE_INFO`; `get_stats_packets` → `STATS_PACKETS` | `commands/device.py:201-204`, `19-21`, `373-377` |
| `send_chan_msg(chan, msg, timestamp=None)` defaults the timestamp to `time.time()` and answers `OK`/`ERROR` | `commands/messaging.py:167-189` |
| `send_login_sync` returns the `LOGIN_SUCCESS` event or `None`; `req_telemetry_sync` returns `payload["lpp"]` or `None` | `commands/messaging.py:37-49`, `commands/binary.py:51-74` |
| `ERROR` reasons `timeout` and `no_event_received` come from the command layer | `commands/base.py:204-208`, `299` |
| `SELF_INFO`: `name`, `tx_power`, `radio_freq` and `radio_bw` (already divided by 1000), `radio_sf`, `radio_cr` | `reader.py:165-193` |
| `CHANNEL_MSG_RECV`: `channel_idx`, `path_len` (255 = direct), `txt_type`, `sender_timestamp`, `text` (`"Name: text"`), optional `SNR`/`RSSI` | `reader.py:275-348` |
| `DEVICE_INFO`: `max_channels`, `ver`, `fw_build`, `model` only when the firmware protocol is >= 3 | `reader.py:420-438` |
| `STATS_PACKETS`: `recv`, `sent`, `flood_tx`, `direct_tx`, ... | `reader.py:505-530` |
| `CHANNEL_INFO`: `channel_name` (null-terminated) | `reader.py:551-570` |
| LPP readings are dicts `{"channel", "type" (a name), "value"}` | `lpp_json_encoder.py:72-83`, `reader.py:787-797` |
| `import meshcore` calls `logging.basicConfig(INFO)` | `meshcore/__init__.py` |

## 8. Commands

| Command | What it does |
|---|---|
| `dusty station init [--network N] [--port P] [--view CH]... [--fake F] [--config C] [--force]` | Writes or updates `station.toml` (mode 0600, directory 0700) and notes on stderr that the network name is public. It lists serial devices by **name only** (`/dev/serial/by-id`; the hidden `--serial-dir` points tests at a temp dir) and never picks one by itself: on a terminal it asks, otherwise it prints the names and asks for `--port`. |
| `dusty station run [--config C] [--fake F]` | Runs until SIGINT/SIGTERM. `--fake` is decided before `MeshcoreRadio` is even imported. With a relay it needs `DUSTY_RELAY_SECRET` and logs in as the network name. |
| `dusty station status [--config C] [--json]` | Reads the state file and the database, never the radio or the broker. Exits 1 if there is no state yet. |
| `dusty station install-service [--config C] [--output PATH]` | Prints a systemd user unit, or writes it to `PATH`. It refuses to write inside `~/.config/systemd` and never runs systemctl: it prints the commands instead. |
| `dusty relay join TOKEN [--channel dusty] [--bridge friends] [--allow-public] [--receive-only] [--transport tcp\|websockets] [--no-tls] [--ca-file F]` | Parses `dusty1:<host>[:<port>]:<network>:<secret>`. The secret goes to `secrets.env` (0600) and is never echoed. `[relay]`, the network and one `[[bridge]]` go to `station.toml`. `Public` is refused without `--allow-public`. A `[[view]]` on the same channel becomes the bridge. |
| `dusty relay leave` | Deletes the secret and empties `[relay]`; the bridges stay. |
| `dusty relay status [--json]` | The relay part of the state file: connection, limits, counters, drops, notices. |
| `dusty watch [--host H] [--port P] [--transport T] [--no-tls] [--ca-file F] [--network N] [--json]` | The `viewer` login (password from `DUSTY_VIEWER_PASSWORD` or a prompt). Pretty-prints status, bridged, view and sensor messages, or one JSON object per line. |

## 9. Deviations from the brief, and open questions

1. **Direct messages.** The brief allows "view-only DMs if the config allows it".
   Neither the frozen config (no such key) nor the frozen `Radio` interface (no DM
   event) has a way in. DMs are therefore never published and never relayed. Adding
   them needs a frozen-interface change (a `DirectMessage` event and a config key).
2. **Overlap echo rule.** The overlap check also drops a downlink whose on-air line
   another station on our mesh already sent (`same_on_air`), not only an original
   whose `ckey` we heard. Without this, two base stations on one mesh would both
   transmit every relayed line.
3. **Limits survive restarts** (the store is replayed). Without that, a crash loop
   would give a fresh burst of 4 on every start.
4. **Defaults for `relay join`**: bridge `friends`, channel `dusty`. Extra flags:
   `--bridge`, `--receive-only`, `--ca-file`, and `--json` on the status commands.
5. `[relay] transmit = false` still subscribes to downlinks, and counts each one as
   `transmit_off`, so `relay status` shows what would have been sent.
6. MeshCore 1.19.0 uses a 32-symbol preamble at SF7, not the assumed 16, so airtime
   is counted 6-12 % low there; its companion text limit is 160 bytes for
   `"<radio name>: " + text`, which a 130-byte line fits (interfaces §16.1, from the
   source). The adapter refuses more than 130 bytes.
7. Sensor logins: `[[sensor]] password_env` names a secret (environment or
   `secrets.env`); the runner resolves it and `MeshcoreRadio` logs in before asking
   for telemetry. Empty means no login.
