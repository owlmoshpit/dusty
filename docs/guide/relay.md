# Joining a relay

A relay passes messages between base stations in different places. Each base station
keeps one connection open to the relay. When your station hears a message on your
bridged channel, it sends the text up; the relay passes it on to the other stations
on the same *bridge*, and each of them transmits it on its own mesh.

The relay is a private service run by the dusty project. You don't install or run
one. You need a **join token** from the person who runs it (the *relay operator*).

## Get a join token

Send the relay operator:

- your **network name**, the public pseudonym you chose for `dusty station init`
  (for example `alpha`);
- which **bridge** you want to join, if you know (for example `friends`, a group of
  meshes that talk to each other).

They send back one line that looks like this:

```text
dusty1:hub.example.org:alpha:3q2-EXAMPLE-SECRET-dZk9
```

That is `dusty1:<relay host>:<your network>:<secret>`. The secret is your station's
password on the relay. Treat the whole token like a password: don't paste it into a
chat with other people, a bug report or a screenshot.

## Join

On the base station computer:

```sh
dusty relay join -
```

Paste the token when it asks (the input is hidden) and press Enter. Reading it this
way keeps the secret out of your shell history and out of the process list. Giving
the token on the command line, `dusty relay join 'dusty1:...'`, also works.

It asks which local channel to bridge (normally `dusty`) and the bridge's name on the
relay, unless you pass `--channel` and `--bridge`. Then it:

- writes the relay host, the bridge and the network name from the token to
  `~/.config/dusty/station.toml` (run `dusty station init` first; join creates the
  file if it is missing, but then it has no radio port yet);
- stores the secret in `~/.config/dusty/secrets.env`, readable only by you;
- prints the limits your station will enforce.

Restart the station (`dusty station run`, or restart its service) so it connects.
Then check:

```sh
dusty relay status
```

To leave: `dusty relay leave` removes the relay settings and the secret; restart the
station and it runs local only. The relay operator can also remove your network at
any time.

## What is bridged, and what isn't

- **Only the channels you list are bridged.** By default that is one private channel
  named `dusty`, with its own secret key on your mesh. The relay operator must also
  add your network to the bridge, so either side can stop it.
- **The MeshCore `Public` channel is not bridged** unless you set
  `allow_public = true` for it in `station.toml`. `Public` is shared by every MeshCore
  user in radio range, and many of them don't want Internet traffic on it. Bridge it
  only if the people around you agree.
- **Direct messages are never bridged.** They stay in your mesh.
- **Camera report lines are not bridged.** Text that matches the format dusty
  cameras use on the mesh is published read-only and never relayed.
- **Messages that already came from the relay are never sent back up.** Every relayed
  message starts with a network tag, and the station never sends up text that starts
  with one. That is what stops loops.

## What other meshes see

A message from your mesh is transmitted on other meshes as:

```text
[alpha] Ann: we're at the trailhead
```

`alpha` is your network name and `Ann` is the name of the radio that sent it. MeshCore
adds the transmitting base radio's own name in front, so on a phone in the other mesh
it reads:

```text
BaseStation: [alpha] Ann: we're at the trailhead
```

A relayed message is cut to fit one radio packet (130 bytes in total, including the
tag), and a cut message ends with `..`. It is never split into two transmissions.

## Rate limits, and why they exist

LoRa radios share the same few frequencies with everyone nearby, and only one radio
can transmit at a time. Every message your base station sends is also repeated by
every repeater in your mesh. A busy channel on another mesh must not be able to fill
your airwaves, so your station limits what comes in from the Internet:

| Limit | Default |
|---|---|
| Transmissions from the Internet, per bridge | 12 per hour, at most 4 in a row, at least 5 seconds apart |
| Airtime used for them | 1 % of each hour, worked out from your radio's own settings |
| Waiting messages | at most 10; the oldest is dropped first |
| Age | a message older than 2 minutes is dropped, never sent late |

The relay also limits each network to 30 messages per hour going up (at most 10 in a
row). Over a limit, messages are dropped, counted, and shown in `dusty relay status`.
They are not queued for later.

To change your station's limits, edit `[limits]` in `station.toml` (the
[example file](../../examples/station.example.toml) lists every one). You can lower
them freely. Before you raise them, think about the people who share your
frequencies. To receive from other meshes without ever transmitting, set
`transmit = false` under `[relay]` (or join with `--receive-only`).

## Two base stations in one mesh

v1 supports one base station per mesh. The relay forwards each message to every
other member of the bridge. If two stations share radio range, each drops a downlink
it has already heard on air and the relay sends both an `overlap` notice; an
occasional double transmission is accepted.

In practice: if a neighbour's station hears your mesh too, a message from another
mesh may now and then go out twice on your air. Each station waits a couple of
seconds before transmitting, so usually the second one hears the first and stays
quiet. If you see "overlap" notices in `dusty relay status`, talk to the other
station's owner: one of you should leave the bridge.

## What the relay operator can see

The relay passes **plain text**. Your station decrypts the `dusty` channel before
sending a message up, so the relay operator can read every bridged message, the
sender's radio name, your network name, and when it was sent. The relay also sees
your station's Internet address. It never sees your channel keys, your direct
messages, or channels you didn't bridge.

Bridge only what you're happy for the relay operator to read. See
[Privacy](privacy.md) for the full picture.

## Watching the relay

```sh
dusty watch
```

`dusty watch` shows every network's messages on the relay as they pass, read-only.
It uses a separate `viewer` login that can never transmit anything. Ask the relay
operator for the viewer password, and put it in `~/.config/dusty/secrets.env` as
`DUSTY_VIEWER_PASSWORD=...` (or set it in the environment). Use
`dusty watch --network alpha` to see one network only.
