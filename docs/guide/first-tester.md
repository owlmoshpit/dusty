# First tester checklist

Thank you for trying dusty. This page is for the first people setting up their own
mesh and base station, and joining a relay run by someone else. It lists what to buy,
the order to do things in, and what to tell us afterwards.

Expect rough edges. Every place where you got stuck, guessed, or had to read the
source is worth reporting, even if you worked it out.

## What to buy

The [Hardware](hardware.md) page explains each item. The short version:

- [ ] 1 × [Heltec WiFi LoRa 32 V4](boards/heltec-v4.md), 915 MHz in the US, with its
      antenna: the base station radio
- [ ] 1 × [Heltec T114](boards/heltec-t114.md) or a second V4, with its antenna and a
      small LiPo: your handheld
- [ ] a phone with the MeshCore app (Android or iOS)
- [ ] an always-on computer: a Raspberry Pi with the 64-bit OS, or a spare Linux PC
- [ ] USB data cables (not charge-only), and a powered USB hub if your ports are weak
- [ ] optional: a [RAK4631](boards/rak4631.md) or a second T114 as a repeater

## Steps, in order

Tick each one off, and note the time it took and anything confusing.

- [ ] 1. **Install** dusty on the base station computer:
      `curl -LsSf https://raw.githubusercontent.com/owlmoshpit/dusty/main/install.sh | sh`
      ([Quickstart](quickstart.md)).
- [ ] 2. **Run the simulation**: `dusty sim demo`. Did the output make sense?
- [ ] 3. **Check the computer**: `dusty doctor`, with no radio plugged in, then again
      with the base radio plugged in.
- [ ] 4. **Flash and configure the base radio** with `dusty setup`, or by hand with
      `dusty radio flash` and `dusty radio config` ([Base station](base-station.md)).
      Save the channel key it prints in your password manager.
- [ ] 5. **Flash and configure the handheld** the same way (role `companion-ble`),
      passing the same key with `--channel-secret -`, then pair it with the MeshCore
      app. Can you see the `dusty` channel in the app?
- [ ] 6. **Write the station's settings**: `dusty station init`. Pick a made-up
      network name.
- [ ] 7. **Try the station without the radio**: `dusty station run --fake demo`
      ([Base station](base-station.md#5-try-the-station-without-the-radio)).
- [ ] 8. **Run the station with the radio**: `dusty station run`, send a message from
      the handheld, then `dusty station status`.
- [ ] 9. **Join the relay**: send your network name to the relay operator, get your
       join token, run `dusty relay join -` and paste it, restart the station, and check
       `dusty relay status` ([Relay](relay.md)).
- [ ] 10. **Talk to another mesh**: send a message on `dusty` from your handheld and ask
       someone on the other mesh whether it arrived as `[yournetwork] YourRadio: text`.
       Then ask them to reply.
- [ ] 11. **Keep it running**: `dusty station install-service --output dusty-station.service`,
       follow the commands it prints, and on a Pi `sudo loginctl enable-linger $USER`
       ([Base station](base-station.md#7-keep-it-running)). Reboot and check it comes back.
- [ ] 12. Optional: **add a repeater** ([Repeaters](repeaters.md)). Change its admin
       password.
- [ ] 13. Fill in your [network sheet](network-sheet.md) and keep it private.

## What to report back

For each problem, or at the end:

- **Where**: the step number above, and the command you ran, exactly.
- **What happened**: the full error message or output (cleaned up as below).
- **What you expected** instead.
- **Your setup**: `dusty --version`, your operating system and version (for example
  "Raspberry Pi OS 64-bit, Bookworm" or "Ubuntu 24.04"), and the board ids from
  `dusty boards`.
- **Time spent** on each step, roughly.
- **Anything in this guide** that was wrong, missing, unclear, or out of order.

Good news is useful too: tell us what worked first time.

## Sending logs without giving away who you are

Output from dusty, esptool and the kernel can contain things that identify you or
your hardware. Before you paste anything into a message or an issue, remove:

- **`/dev/serial/by-id/` names.** They contain your boards' serial numbers, and
  sometimes a MAC address. Replace each with `/dev/serial/by-id/usb-EXAMPLE-if00`.
- **MAC addresses**: six pairs of hex digits separated by colons, such as
  `xx:xx:xx:xx:xx:xx` with real digits in place of the x's.
- **Your join token, your relay secret, channel keys and passwords.** Never send
  `~/.config/dusty/secrets.env` or its contents. If you think you leaked the token,
  tell the relay operator so they can issue a new one.
- **Your home folder path** (it contains your user name) and your computer's name.
- **Radio names**, if they are real names or places.
- **Internet addresses**, if any appear.

A quick way to do most of it on Linux or macOS. It replaces your home path, by-id
names, MAC addresses and USB serial numbers (in `dmesg` output); read the result
before you send it anyway:

```sh
dusty doctor 2>&1 | sed -E \
    -e "s#$HOME#~#g" \
    -e 's#/dev/serial/by-id/[^ ]*#/dev/serial/by-id/usb-EXAMPLE-if00#g' \
    -e 's#([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}#xx:xx:xx:xx:xx:xx#g' \
    -e 's#(SerialNumber: ).*#\1EXAMPLE#' \
    > dusty-report.txt
```

Replace `dusty doctor` with whichever command failed. Then open `dusty-report.txt`,
check it by eye, and send it.

Don't send screenshots of the MeshCore app's contact list or map: they show other
people's radio names and positions.
