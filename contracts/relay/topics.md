# Relay contract, version 1

The rules every station, relay and viewer follows on the broker. Code:
`src/dusty/topics.py` and `src/dusty/wire.py`. Golden vectors: `../vectors/relay_*.json`
(regenerate with `python3 contracts/vectors/generate.py`; never by hand).

## Topics

All topics live under `dusty/v1/`. `<net>` (network) and `<bridge>` are single topic
levels matching `^[a-z0-9_-]{1,32}$`. `relay` and `viewer` are broker logins, so they
can never be network names. `<slug>` is a channel or node name, lowercased, with runs
of anything outside `[a-z0-9_-]` replaced by `-`, trimmed and cut to 48 characters
(`#Garden Pi/2` becomes `garden-pi-2`).

| Topic | Writer | Readers | Payload | Retained |
|---|---|---|---|---|
| `dusty/v1/status/<net>` | station `<net>` (also its last will) | relay, viewers | Status | yes |
| `dusty/v1/up/<net>/bridge/<bridge>` | station `<net>` | relay, viewers | Envelope | no |
| `dusty/v1/up/<net>/chan/<slug>` | station `<net>` | viewers | ViewMessage | no |
| `dusty/v1/up/<net>/sensor/<slug>` | station `<net>` | viewers | SensorMessage | no |
| `dusty/v1/down/<net>/bridge/<bridge>` | relay | station `<net>` | Envelope | no |
| `dusty/v1/notice/<net>` | relay | station `<net>` | Notice | no |

A station subscribes to `dusty/v1/down/<net>/bridge/+` and `dusty/v1/notice/<net>`.
The relay subscribes to `dusty/v1/up/+/bridge/+` and `dusty/v1/status/+`. A viewer
subscribes to `dusty/v1/up/#` and `dusty/v1/status/#`.

Sessions are clean and nothing but status is retained: a station that was offline
receives nothing old when it returns.

## Logins and ACL

One login per network: username = network name, password = a random secret made by
the relay operator (the join token). The MQTT client id is also the network name, so a
second station with the same login replaces the first. `viewer` is read-only.
`relay` is the relay daemon. The reference ACL is [`acl`](acl).

Verified against eclipse-mosquitto 2.1.2:

- `pattern` lines apply to every login, including `viewer`; `deny` entries win over
  every grant. That is why the reference ACL denies `viewer` its own `%u` topics.
- Subscribing to any filter succeeds; each delivered message (live or retained) is
  checked for read access on its concrete topic.
- A publish the ACL refuses is dropped silently (MQTT 3.1.1 still acknowledges it).

## Payloads

All payloads are UTF-8 JSON objects of at most 1024 bytes, with `"v": 1`. Receivers
ignore keys they do not know (a new optional key keeps `v`); a breaking change gets
`dusty/v2/` topics and the relay serves both for one release.

### Envelope (`envelope.schema.json`)

```json
{"v":1,"id":"bde27a15ef51c986","ckey":"2f204fb281610fd5","origin":"bravo","bridge":"friends","sender":"Bob","text":"at the trailhead","sent_at":1765100000,"heard_at":1765100002,"hops":1}
```

| Key | Meaning |
|---|---|
| `origin` | the network whose radio heard the message; unchanged on the downlink |
| `bridge` | the relay-side bridge name (not the local channel name) |
| `sender`, `text` | from MeshCore's `Name: message` (sender `""` if there was no prefix) |
| `sent_at` | the sender's clock in unix seconds as heard, `0` if its clock was unset |
| `heard_at` | the origin station's clock in unix seconds when heard |
| `hops` | mesh path length when heard, `0` if unknown |

Ids, with `ts = sent_at if sent_at > 0 else heard_at - heard_at % 30`:

```
id   = sha256("<origin>|<bridge>|<sender>|<ts>|<text>")[:16]
ckey = sha256("<sender>|<ts>|<text>")[:16]
```

UTF-8 input, integers in decimal, lowercase hex. `id` differs per network; `ckey` is
the same for the same message whichever network heard it (overlap detection).

Limits code enforces beyond the schema: `text` 1-400 UTF-8 bytes, `sender` at most 32
characters without control characters, `origin` not reserved, and `id`/`ckey` must
match the fields.

### Status (`status.schema.json`)

`{"v":1,"state":"online","at":1765100000,"radio":"up"}`. The last will is
`{"v":1,"state":"offline","at":0,"radio":"unknown"}`. `radio` is `up`, `down` or
`unknown`. A station republishes `online` after every reconnect.

### Notice (`notice.schema.json`)

`{"v":1,"kind":"overlap","at":1765100100,"bridge":"friends","other":"bravo","id":"","detail":"alpha and bravo hear each other"}`.
Kinds: `rate_limited`, `overlap`, `rejected`, `info`. Unknown kinds are read as `info`.

### ViewMessage (`view.schema.json`) and SensorMessage (`sensor.schema.json`)

`{"v":1,"origin":"alpha","channel":"Family","sender":"Ann","text":"hi","sent_at":1765100000,"heard_at":1765100001,"hops":0}`

`{"v":1,"origin":"alpha","node":"GardenSensor","readings":[{"channel":1,"type":"temperature","value":21.5}],"heard_at":1765100000}`

## On air

A downlink is transmitted as `[<origin>] <sender>: <text>` (or `[<origin>] <text>`
when the sender is empty), cut to at most **130 UTF-8 bytes** on a code-point boundary
and ending with `..` when cut. The bytes include the marker and the `..`.

The marker regex `^\[[a-z0-9_-]{1,32}\] ` is the loop guard: a station never sends up
a heard message whose text (after `Name: `) matches it, even a hand-typed one.

## What a relay must do

1. Accept `up/<net>/bridge/<b>` only from login `<net>` (the ACL enforces it).
2. Parse the envelope, set `origin` to `<net>` from the topic and reject the message
   when `id` no longer matches (a forged origin). Reject invalid payloads.
3. Forward only between networks that are members of bridge `<b>` in its own
   configuration, to `down/<member>/bridge/<b>`, never back to the origin, with the
   envelope unchanged.
4. Never forward anything it published itself (single hop).
5. Drop an `id` seen in the last 10 minutes. When two networks send up the same `ckey`
   within 10 minutes, forward neither copy to the other and send both a `notice` of
   kind `overlap`.
6. Cap uplinks per network (default 30 per hour, burst 10) and tell the network with
   a `rate_limited` notice.
