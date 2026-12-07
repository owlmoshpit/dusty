# What dusty is

dusty links small LoRa radio meshes in different places, so a message typed on a
handheld in one place can reach handhelds in another. Each place runs
[MeshCore](https://github.com/meshcore-dev/MeshCore), free firmware that turns cheap
LoRa boards into a mesh: radios pass messages to each other with no Internet and
no phone network. A *base station* (one radio plugged into an always-on computer)
connects your mesh to the Internet. A *relay* is a small server that passes messages
between base stations, so meshes that are far apart can talk on one shared channel.
The `dusty` command sets all of this up for you: it picks and flashes the radios,
configures them, runs the base station and joins the relay.

## The parts, in words

Picture two places, *alpha* and *bravo*, each with its own mesh:

```text
  alpha's mesh (radio)                                    bravo's mesh (radio)

  handheld --- repeater --- base radio                    base radio --- handheld
  (phone app                 | USB                          | USB
   over Bluetooth)           |                              |
                        base station  ----- Internet -----  base station
                        (a Pi or PC)          |             (a Pi or PC)
                                              |
                                            relay
                                   (run by the dusty project)
```

- **Handheld**: a radio you carry, paired with the MeshCore phone app over Bluetooth.
  This is where people read and type messages.
- **Repeater**: an optional radio placed high up that passes messages on, so the mesh
  covers more ground.
- **Base radio**: a radio plugged into the base station's computer over USB.
- **Base station**: the `dusty station` program on a computer that is always on, such
  as a Raspberry Pi. It listens to one channel on your mesh and talks to the relay.
- **Relay**: a server on the Internet. It passes messages between the base stations
  that share a *bridge* (a named group of networks). You don't run it: the person who
  invites you gives you a join token.

## What crosses the Internet, and what doesn't

- Only one channel is bridged: a private channel called `dusty` that dusty creates on
  your radios. The MeshCore `Public` channel is never bridged unless you turn that on
  deliberately.
- Direct messages between two people are never bridged.
- A message from another mesh arrives on your radios as `[bravo] Bob: see you at six`,
  so everyone can see where it came from.
- Your base station limits how often it transmits messages that came from the
  Internet, because radio airtime is shared with everyone nearby.

The [relay page](relay.md) has the full rules, and [privacy](privacy.md) says who can
read what.

## Where to start

1. [Quickstart](quickstart.md): install dusty and watch two simulated meshes talk, with
   no hardware at all.
2. [Hardware](hardware.md): what to buy for a first real setup, and why.
3. [Base station](base-station.md), then [joining a relay](relay.md).

Everything here is also in the terminal: `dusty guide` lists the pages and
`dusty guide quickstart` prints one.
