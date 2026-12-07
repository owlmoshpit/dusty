# dusty

dusty links MeshCore LoRa meshes over the Internet. One command-line tool helps you
pick and flash supported radios, run a base station next to your mesh, and bridge one
private channel with other meshes through a relay, with strict limits on how much
airtime the Internet may use.

- Nothing from the Internet reaches your mesh unless you bridge a channel, and the
  station caps every transmission.
- Messages from other meshes arrive as `[network] Name: text`.
- Try it without hardware: `dusty sim demo`.

**Install:** coming soon (a one-line installer from this repository).

Status: under construction. Interfaces for contributors: `docs/design/interfaces.md`.

License: MIT.
