# dusty contracts

Formats that cross a boundary between programs, kept in one place so station, relay,
simulator and camera code cannot drift.

```
VERSION                   one integer, bumped on any change here (examples excepted)
relay/topics.md           topic layout, payloads, ids, on-air format, what a relay must do
relay/*.schema.json       JSON Schema for each payload (envelope, status, notice, view, sensor)
relay/acl                 reference mosquitto ACL for a relay broker
relay/api-status.example.json  an example relay /api/status body (the status page reads it;
                          an example, not a versioned schema)
mesh/lines.toml           the camera's LoRa text-line grammar (canonical copy)
vectors/relay_*.json      golden vectors replayed by the tests
vectors/generate.py       regenerates the vectors from the formulas, independent of src/
```

The installed package carries this directory too: `dusty.contracts_dir()` returns it.
Consumers in other repos vendor what they need at a tag and record the tag.
