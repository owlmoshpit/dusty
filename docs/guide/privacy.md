# Privacy

What dusty makes public, what the relay operator can see, and what never leaves your
mesh. Read this before you join a relay.

## Public: anyone can see it

- **Your network name.** The relay's status page lists every network, whether it is
  online, and how many messages it has passed. That is why the name should be a
  pseudonym, not your surname or your town.
- **Your radios' names, and whatever MeshCore broadcasts.** This is MeshCore, not
  dusty: every radio regularly announces its name (an *advert*) to everyone in radio
  range, and a radio announces its position too if you set one. Don't name radios
  after people or addresses, and leave the position unset if you don't want it known.
- **Anything on the MeshCore `Public` channel.** Everyone in range with MeshCore can
  read it. dusty doesn't bridge it unless you turn that on.

## Other meshes on your bridge

People on the other meshes see each bridged message as `[yournetwork] RadioName: text`.
They see your network name, the sending radio's name, and the text. Anyone in radio
range of their mesh who has their `dusty` channel key sees it too.

## The relay operator

The relay passes plain text, so the person who runs the relay can read:

- every message on your bridged channel, with the sending radio's name and the time;
- what's on channels you publish read-only (`[[view]]`) and sensor readings you
  publish (`[[sensor]]`);
- your station's Internet address and when it is online;
- how many messages your station sent and received, and what it dropped.

Anyone with the relay's read-only viewer password (`dusty watch`) can read the same
bridged messages, read-only channels and readings.

dusty has no end-to-end encryption between meshes yet. Bridge only what you're happy
for the relay operator to read.

## What stays on your computer and your mesh

- **Direct messages.** Never bridged, never sent to the relay.
- **Channels you didn't list.** Only channels under `[[bridge]]` or `[[view]]` in
  `station.toml` ever leave your mesh.
- **Channel keys.** The `dusty` channel's key stays on your radios (and wherever you
  wrote it down). dusty doesn't store it, and the relay never sees it.
- **Radio identity keys and admin passwords.** They stay on the radios.
- **Your relay secret** (from the join token) is stored in
  `~/.config/dusty/secrets.env`, readable only by you. It is sent only to the relay,
  as your station's password.
- **The station's database** in `~/.local/state/dusty/` (what was heard and sent, for
  duplicate checks and limits) stays on the base station computer.
- **Your hardware list, ports, serial numbers and locations.** dusty never sends them
  anywhere. Keep your notes on the [network sheet](network-sheet.md), outside any
  repository.

## Things to be careful with

- **`/dev/serial/by-id/` names contain serial numbers** (sometimes a MAC address).
  `dusty doctor` and error messages can show them. Remove them before you share output.
- **The join token is a password.** Don't share it, and don't put it in a screenshot.
- **`secrets.env` holds your relay secret** (and the viewer password, if you have
  one). Never send it to anyone, and keep it out of
  backups that others can read.
- **Logs and screenshots** can contain radio names, network names, the path of your
  home folder (which includes your user name) and your computer's name. [First tester](first-tester.md) shows
  how to clean them up before sending.

## Leaving

`dusty relay leave` deletes the relay settings and the secret from your computer;
after a restart the station runs local only. Ask the relay operator to delete your network on their side
too; that removes your login and your name from the status page.
