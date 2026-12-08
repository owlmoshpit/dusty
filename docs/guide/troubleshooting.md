# Troubleshooting

Start with:

```sh
dusty doctor
```

It checks serial port permissions, services that grab USB serial ports, uv, and
which radios are plugged in, and says how to fix what it finds. The sections below
cover the same problems in more detail, and the ones it can't check.

## No serial port appears

You plug the radio in and nothing new shows up in `ls -l /dev/serial/by-id/`.

1. **Cable.** Many USB-C cables carry power only. Try a cable you know moves data.
2. **Power.** Some boards (the [Heltec V4](boards/heltec-v4.md) in particular) don't
   start properly on an unpowered USB hub or a weak front-panel port. Use a rear port
   on the computer or a hub with its own power supply.
3. **Watch the kernel log** while you plug it in: `sudo dmesg -w`. Errors such as
   `error -71` or `error -110` mean a cable, power or hub problem, not a firmware one,
   even if the board's screen looks fine.
4. **Bootloader mode.** A board stuck in its bootloader can show up under a different
   name, or as a USB drive. Unplug it, wait, and plug it back in.

## Permission denied

`dusty` (or esptool, or nrfutil) says it can't open `/dev/ttyACM0` or the by-id path.

On Debian, Ubuntu and Raspberry Pi OS, serial ports belong to the `dialout` group
(`uucp` on Arch):

```sh
sudo usermod -aG dialout $USER
```

Then log out and back in (or reboot). `groups` should now list `dialout`. Don't run
dusty with `sudo` to get around this.

## A radio disappears, or flashing fails halfway

The port appears, then vanishes after a few seconds, or a flash stops partway.

- **ModemManager** (installed on most desktop Linux systems) opens every new USB
  serial port for a few seconds to see whether it is a modem. That confuses radios and
  breaks flashing. Unless you use a mobile-data modem, stop and disable it:

  ```sh
  sudo systemctl disable --now ModemManager
  ```

  To keep it but stop it touching one board, add a udev rule that sets
  `ENV{ID_MM_DEVICE_IGNORE}="1"` for that board's USB vendor and product id (shown by
  `lsusb`).
- **brltty**, a braille display service on some Ubuntu versions, claims USB serial
  chips (CH340, CP210x and similar) as braille displays, and the port disappears at
  once. If you don't use a braille display: `sudo apt remove brltty`.
- **Another program has the port**: see below.

## "Port is busy" or "Resource temporarily unavailable"

Only one program can use a serial port at a time. The usual culprit is the base
station itself: stop `dusty station` (or its service) before you run
`dusty radio info`, `dusty radio config` or a flash on that radio. To see what has a
port open:

```sh
fuser -v /dev/ttyACM*
```

## dusty says "refusing"

Before it flashes, configures or reads a radio, dusty checks the port and refuses
when:

- **another program has it open** (a running station, a serial monitor, the
  MeshCore command line tool). Stop that program first.
- **the port is protected.** You can list ports dusty must never touch, such as your
  live base station's radio, in `~/.config/dusty/radio.toml`:

  ```toml
  protected_ports = ["/dev/serial/by-id/usb-EXAMPLE-if00"]
  ```

  or in the `DUSTY_PROTECTED_PORTS` environment variable (paths separated by `:`).
  `dusty doctor` shows which ports are protected, free or in use.
- **the port's USB name doesn't match the board** you gave to `dusty radio flash`.
  A brand-new board, or one sitting in its bootloader, can show a different name.
  If you are sure it is the right board, add `--force`. It never overrides the two
  checks above.

## The port name keeps changing

`/dev/ttyACM0` and `/dev/ttyUSB0` are handed out in plug-in order, so they change
between boots and when you add another board. Always use the stable name under
`/dev/serial/by-id/`; it is tied to the board itself. The by-id name contains the
board's serial number, so remove it before you share logs (see
[first tester](first-tester.md#sending-logs-without-giving-away-who-you-are)).

On macOS there is no by-id folder; radios appear as `/dev/cu.usbmodem...`, and that
name is usually stable for one board on one port.

## An ESP32-S3 board won't flash, or is stuck after flashing

- **The write stalls.** Try another cable and port, and keep the board off hubs. See
  the [Heltec V4 page](boards/heltec-v4.md#flash-it-with-dusty) for what dusty runs.
- **The board stays blank after flashing.** It may be waiting in its bootloader. Press
  its reset button, or unplug it and plug it back in. dusty ends a flash with a
  watchdog reset to avoid this.
- **Odd behaviour after changing firmware or role.** Flash again with dusty, which
  erases the chip first.

## An nRF52 board won't enter update mode

dusty uses a 1200-baud "touch" to reboot the board into its bootloader. If that
doesn't work:

- Press the reset button twice quickly to start the bootloader by hand (a USB drive
  usually appears), then run the flash command again.
- While in the bootloader, the board's by-id name can be different. Check
  `ls -l /dev/serial/by-id/` and use the `/dev/ttyACM` number for the flash command.
- Or flash the `.uf2` file by copying it onto that USB drive. See the
  [T114 page](boards/heltec-t114.md#flash-it-without-any-tools-uf2).

## Radios don't hear each other

- **Radio settings.** Every radio in the mesh must use the same frequency, bandwidth,
  spreading factor and coding rate. A freshly flashed MeshCore radio starts on a
  European frequency. Check each with `dusty radio info`, and fix with
  `dusty radio config --preset us` (or your region's preset).
- **Antennas.** Attached, for the right band (915 MHz vs 868 MHz), and on the LoRa
  connector, not the Bluetooth one.
- **The channel key.** Radios hear each other's adverts but not the `dusty` channel:
  their channel keys differ. Give every radio the key the first `dusty radio config`
  printed (`--channel-secret -`), or paste it into the MeshCore app. See
  [Base station](base-station.md#3-put-the-dusty-channel-on-your-handhelds).
- **Distance.** Try with the radios in the same room first, then move them apart.
- **Too close.** Two radios a few centimetres apart can swamp each other; keep them a
  metre or so apart.

## Messages from other meshes don't arrive

Check, in order:

1. `dusty station status`: is the radio up, and is the station running?
2. `dusty relay status`: is the station connected to the relay? Has it received
   anything? Did it drop messages, and why (rate limit, airtime, too old, overlap)?
3. Is `transmit = false` set under `[relay]` in `station.toml`? Then nothing is ever
   transmitted.
4. Is your network on the bridge? The relay operator must add it; ask them.

## Your messages don't reach other meshes

- Are you typing on the bridged channel (`dusty`), not `Public` or a direct message?
- Does your message start with something like `[name] `? Text that looks as if it was
  already relayed is never sent up.
- Does `dusty station status` show the message as heard? If not, the base radio didn't
  hear it: check range and the channel key.
- Does `dusty relay status` show a rate-limit or overlap notice from the relay?

## The station can't connect to the relay

The station log says `relay not reachable yet (...)`, and `dusty relay status` shows
`not connected (...)`. The text in brackets says why:

- **"Not authorized"**: the secret is wrong or your network was removed. Ask the relay
  operator for a new token and run `dusty relay join` again.
- **"no answer" or "connection refused"**: check the computer's Internet connection,
  and that it can reach the relay host on port 443 (some networks block unusual
  traffic; the relay uses the same port as web pages).
- **"certificate is not trusted"**: check that the computer's clock is right
  (`timedatectl` on Linux).

After a relay restart the station reconnects by itself within about 30 seconds.

## Still stuck

Collect `dusty --version`, `dusty doctor` and the error message, remove anything
identifying as described in [first tester](first-tester.md#sending-logs-without-giving-away-who-you-are),
and ask the person who invited you, or open an issue on the
[dusty repository](https://github.com/owlmoshpit/dusty/issues).
