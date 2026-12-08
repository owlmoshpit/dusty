# Quickstart

This page gets dusty installed and shows it working without any hardware. It takes
about five minutes. You need Linux (a Raspberry Pi with the 64-bit OS is fine) or
macOS, and an Internet connection. On Windows, use WSL.

## 1. Install

```sh
curl -LsSf https://raw.githubusercontent.com/owlmoshpit/dusty/main/install.sh | sh
```

The installer does three things:

1. It installs [uv](https://docs.astral.sh/uv/), a Python tool installer, if you
   don't already have it. uv fetches a suitable Python for itself, so your system
   Python doesn't matter.
2. It runs `uv tool install` to put the `dusty` command in `~/.local/bin`.
3. It prints the next steps.

It doesn't need `sudo`, and it doesn't change anything outside your home directory.
If it says `~/.local/bin` is not on your `PATH`, open a new terminal or run the line
it prints.

Check that it worked:

```sh
dusty --version
dusty --help
```

To install a particular release instead of the latest code, set `DUSTY_REF` to a tag,
for example `curl -LsSf https://raw.githubusercontent.com/owlmoshpit/dusty/main/install.sh | DUSTY_REF=v0.1.0 sh`.

## 2. Watch two meshes talk (no hardware)

```sh
dusty sim demo
```

This starts two simulated meshes, `alpha` and `bravo`, each with a simulated base
station, linked by a demo forwarder, all inside one process on your computer. A
scripted conversation then plays out and is printed as a timeline. Things to look
for:

- A message typed on `alpha`'s `dusty` channel is sent on `bravo`'s air once, as
  `[alpha] Name: text`.
- The reply comes back to `alpha` once, and nothing echoes back and forth.
- Messages on other channels, and direct messages, stay in their own mesh.

Nothing is sent over the Internet and no radio is used. To see repeaters, try
`dusty sim demo --loss 0.2 --repeaters 1`: a radio that missed a packet may get it
`via Repeater1`. `--seed` picks another run; `--seed 4` also loses some for good.

## 3. Check your computer

```sh
dusty doctor
```

`dusty doctor` checks what working with real radios needs: permission to open serial
ports, services that grab USB serial ports (ModemManager, brltty), that uv is
present, and which radios are plugged in. It tells you how to fix each problem it
finds. Run it again after you plug in a radio.

## 4. Set up real radios

When you have hardware (see [Hardware](hardware.md) for what to buy):

```sh
dusty setup
```

The setup wizard asks which boards you have and what each one should do (base
station, handheld or repeater). For each board it shows the board's page from this
guide, flashes the MeshCore firmware, and sets the name, the radio settings and the
private `dusty` channel. At the end it writes your base station's settings.

You can also do each step by hand. The [Base station](base-station.md) page walks
through the same steps one command at a time.

## Where next

- [Hardware](hardware.md): what to buy and why.
- [Base station](base-station.md): run `dusty station` on an always-on computer.
- [Relay](relay.md): join a relay so your mesh can talk to other meshes.
- [Troubleshooting](troubleshooting.md): when a radio doesn't show up or won't flash.

## Update or remove dusty

```sh
uv tool upgrade dusty        # update to the latest version of the same source
uv tool uninstall dusty      # remove it
```

Running the installer again also updates dusty.

Your settings are in `~/.config/dusty/`, downloaded firmware is in
`~/.cache/dusty/firmware/`, and the station's database is in `~/.local/state/dusty/`.
Uninstalling leaves these alone; delete them yourself if you want them gone.
