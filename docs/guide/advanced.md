# Advanced

Things to try once a basic mesh and base station work.

## Several repeaters

- Add repeaters one at a time, and check after each one that it helps (messages get
  through from somewhere they didn't before).
- Space them out. Repeaters that all hear each other add airtime without adding
  range: every one of them sends every flooded message again.
- MeshCore limits how far a message can travel in hops. On a repeater,
  `set flood.max <hops>` (0 to 64) makes it drop messages that have already taken more
  hops than that. A small mesh rarely needs more than a few hops, and a lower limit
  stops far-away traffic from using your airtime.
- Give each repeater its own name (`Repeater1`, `Repeater2`, `HillRepeater`) and its
  own admin password, and note where it is on your [network sheet](network-sheet.md).

## Solar repeaters

An nRF52 repeater (the [RAK4631](boards/rak4631.md) is the usual choice) uses little
enough power to run from a small battery and a small solar panel all year in many
places.

- **Board**: a RAK4631 on a WisBlock base board that has a solar input, or another
  nRF52 board with a charger.
- **Battery**: a LiPo or Li-ion cell. Check polarity before connecting. Cold weather
  reduces capacity, and most lithium cells must not be charged below freezing.
- **Panel**: one that matches the board's solar input. Ask the board maker or check its
  documentation for the voltage it accepts.
- **Box**: weatherproof, with the antenna outside or a short, good cable to it, and a
  small vent or desiccant against condensation.
- **Mounting**: as high as you can, the panel facing the sun (south in the northern
  hemisphere), the antenna vertical and clear of the panel's metal frame.

Set the clock and change the admin password before it goes up (see
[Repeaters](repeaters.md)). Afterwards, check on it from the MeshCore app.

## More than one network

A dusty *network* is one mesh with one base station. dusty v1 allows one station per
network.

- **Two meshes, two places, one person**: run a base station in each place, each with
  its own network name and join token, and put both on the same bridge.
- **Two stations on one computer**: give each its own settings file and radio:
  `dusty station init --config ~/.config/dusty/cabin.toml ...`, then
  `dusty station run --config ~/.config/dusty/cabin.toml`. Each needs its own join
  token.
- **Two stations in one mesh**: avoid it. See
  [Relay](relay.md#two-base-stations-in-one-mesh).

## Cameras

dusty's sibling project [dusty-cam](https://github.com/wroscoe/dusty-cam) makes small
wildlife and trail cameras that report what they see over the mesh. The camera tools
are a plugin for the `dusty` command:

```sh
dusty add cam          # shows the install command
dusty add cam --yes    # runs it
dusty cam --help
```

`dusty add cam` reinstalls dusty from the same source you installed it from, with the
camera plugin added. Camera report lines on the mesh are never bridged to other
meshes; the station publishes them read-only. Building and setting up the cameras
themselves is covered in the dusty-cam repository. The printed cases and the camera
boards are in [dusty-hardware](https://github.com/wroscoe/dusty-hardware).

## Sensor telemetry

MeshCore nodes can report readings such as temperature, humidity and battery voltage.
The base station can ask a node for its readings on a schedule and publish them
read-only to the relay, where `dusty watch` shows them. Add a `[[sensor]]` section to
`station.toml` for each node:

```toml
[[sensor]]
name = "GardenSensor"     # the node's advertised name
every_minutes = 30        # at least 5, to spare airtime
password_env = ""         # the name of a secrets.env key holding the node's login, if it needs one
```

If the node needs a login, put the password in `~/.config/dusty/secrets.env` under the
name you chose (for example `GARDEN_SENSOR_PASSWORD=...`) and set
`password_env = "GARDEN_SENSOR_PASSWORD"`. Passwords never go in `station.toml`.
Readings are never transmitted on other meshes.

## Read-only channels

To let viewers on the relay read a channel without bridging it, list it as a view:

```toml
[[view]]
channel = "Family"
```

The station publishes what it hears on that channel to the relay, read-only. Nothing
is ever transmitted from it, and other meshes don't get it on their air. Remember that
the relay operator, and anyone with the viewer password, can read it.

## Receive only

To hear other meshes without your station ever transmitting what they send, set this
in `station.toml`:

```toml
[relay]
transmit = false
```

Your mesh's messages still go up to the relay; nothing comes back down onto your air.

## Custom radio presets

Every radio in a mesh must use the same frequency, bandwidth, spreading factor and
coding rate, or they can't hear each other. dusty's presets (`dusty radio config
--preset ...`) set all four at once; `--preset us` is MeshCore's recommended
US/Canada setting: 910.525 MHz, 62.5 kHz, spreading factor 7, coding rate 4/5.

If your area's MeshCore users use other settings, match them so you're part of the
same mesh. If you want a mesh of your own, you can choose other values:

- **Higher spreading factor** (8 to 12): longer range, but each message takes much
  longer to send, so it uses more airtime. With 62.5 kHz bandwidth, a typical relayed
  message takes about 0.3 seconds at spreading factor 7 and over 7 seconds at 12, so
  the station's 1 % airtime limit runs out much sooner.
- **Wider bandwidth** (125 or 250 kHz): faster, but shorter range.
- **Frequency**: must be inside your country's licence-free band, and every radio in
  the mesh must match.

`dusty radio config --preset` also takes the four values directly, for any radio,
companion or repeater:

```sh
dusty radio config --port /dev/serial/by-id/usb-EXAMPLE-if00 --name Repeater1 --preset 869.618,62.5,8,5
```

The order is frequency (MHz), bandwidth (kHz), spreading factor, coding rate (5 means
4/5). You can also use a repeater's console (`set radio ...`, then `reboot`) or the
MeshCore app's radio settings on a companion.

## Many companions on one computer

Each radio has its own `/dev/serial/by-id/` path, so several can be plugged in at
once. `dusty doctor` lists them. Only one program can use a port at a time.
