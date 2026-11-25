# Home Assistant bench procedure (spikes S3, S4, S5)

This is the written procedure for the steps only you can do on your Home Assistant. The
executor has prepared the code first and proved its refusals with tests: nothing below
makes any script touch your home until you have done the steps and the executor has
written the exposure record.

What the code will and will not do (plan 01-22, decisions D-05 to D-08):

- It acts only on **one test helper** that you create (an `input_boolean`). Every other
  tool name, device, area, domain, wildcard and WebSocket message type is refused by
  `spikes/common/ha_guard.py`, and the refusals are unit tested.
- Before and after every run it reads the state (ids and states only, no attributes) of
  lights, switches, covers, locks, alarm panels, input booleans, fans, climate, valves,
  sirens, humidifiers and water heaters, and aborts if anything but the helper changed.
- It uses a **non-admin** user. A token that belongs to an administrator is refused.
- The token lives only in `.local/ha.env` (mode 600, gitignored). The executor never reads
  or prints it; the loader hides it from logs, reprs and error messages.
- Only one spike script runs against Home Assistant at a time (a lock file).
- Captured data is scrubbed (default-deny) before it is written to a tracked path.
- The fake satellite and the recorder never keep audio that is not yours to keep: the fake
  satellite counts and discards audio; the recorder stores only the six sentences you
  speak, under `.local/wav/`, never uploaded or played back.

## Your steps

Do these in order. Do not paste the token into chat. When a step asks for an answer, give it
to the executor in the form shown in the answers table below, without names, host names or
addresses.

1. **Create the test user.** In Home Assistant create a user named `mosaico-spike` that is
   **not** an administrator, and log in once as that user.
2. **Create the token and the helper.** As that user create a long-lived access token. Write
   it with your own editor into `.local/ha.env` in the repository folder, then run
   `chmod 600 .local/ha.env`. The file holds these lines (keys only here; fill in your
   values in the editor):

   ```
   HA_URL_HTTP      the plain LAN address of Home Assistant: http, host, port
   HA_URL_HTTPS     the same over TLS: https, host, port
   HA_TOKEN         the long-lived access token
   HA_CA_PEM        optional: absolute path of a CA file, for a private CA or a self-signed endpoint
   HA_HELPER_ENTITY input_boolean.mosaico_test
   HA_HELPER_NAME   mosaico test lamp
   HA_PIPELINE_ID   optional: the id of the pipeline to use
   ```

   Each line is `KEY=value` (no spaces around the equals sign). Create a helper of type
   *toggle* named `mosaico test lamp` (its entity id is `input_boolean.mosaico_test`) and
   expose it to Assist, with that exact name and no alias.
3. **Check what Assist exposes.** In Settings > Voice assistants > Expose, look at which other
   entities are exposed. Tell the executor only the **count per domain** and whether locks,
   covers, alarms or garage doors are among them. Do not list names.
4. **Enable the MCP Server integration** and choose the Assist API for it. Note whether the
   `/api/mcp` and `/api/mcp/assist` endpoints are available (yes or no for each).
5. **Tell the executor** your Home Assistant Core version; which pipelines exist and which
   speech-to-text, text-to-speech and conversation engine each one uses (the engine's kind
   is enough); whether *Prefer handling commands locally* is on; and the TLS trust type of
   the HTTPS endpoint (what its TLS trust rests on): public CA, private CA (put the CA file under `.local/` and name its
   path in `HA_CA_PEM`), or self-signed.
6. **Join the device to Wi-Fi** on the same LAN as Home Assistant, using the on-device setup if
   needed (answer: done or not done).
7. **Record your voice once** at your desk, or choose the Home Assistant voice instead (see
   the commands below). The recorder shows each of six short sentences, waits for you to press
   Enter, records five seconds at 16 kHz mono, and stores the file under `.local/wav/`. Nothing
   is uploaded or played back. Answer: `recorded` or `use TTS`.
8. **Adopt the fake satellite.** Start it in a terminal (command below) and leave it running.
   In Settings > Devices look for a discovered Wyoming satellite named `mosaico-spike`, add
   it, and report: discovered yes or no, adopted yes or no, the entity name shown (kind only),
   and any error text. Remove it again when the executor says it has the evidence. Stop the
   fake satellite with Ctrl-C.

If any step cannot be done, say `hold` and which step.

## Commands

Run these from the repository folder. The fake satellite needs the Home Assistant virtual
environment (`wyoming` and `zeroconf`); the recorder needs only `python3` and `arecord`
(package `alsa-utils`).

Record the six sentences (step 7):

```
python3 spikes/03-ha-payloads/scripts/record_utterances.py
```

Useful options: `--list` shows which files exist, `--only <id>` records one sentence again,
`--device <name>` picks the microphone (see `arecord -L`), `--seconds <n>` changes the length.

Start the fake Wyoming satellite (step 8):

```
.local/venv-ha/bin/python spikes/05-wyoming/scripts/fake_satellite.py
```

It listens on port 10700, announces `_wyoming._tcp.local.` over mDNS under the name
`mosaico-spike`, prints one line per message type that Home Assistant sends (never the
contents), and prints a summary when you stop it. To run it without announcing anything,
add `--no-advertise`. To pick the address it announces, add `--advertise-ip <address>`.

## Answers (filled in by the executor from your replies, without names or addresses)

| step | question | answer |
| --- | --- | --- |
| 3 | exposed entities per domain (counts) | |
| 3 | locks, covers, alarms or garage doors exposed | |
| 4 | `/api/mcp` available | |
| 4 | `/api/mcp/assist` available | |
| 5 | Home Assistant Core version | |
| 5 | pipelines and engine kinds (speech-to-text, text-to-speech, conversation) | |
| 5 | prefer handling commands locally | |
| 5 | TLS trust type of the HTTPS endpoint | |
| 6 | device on the same LAN | |
| 7 | recorded or use TTS | |
| 8 | satellite discovered | |
| 8 | satellite adopted | |
| 8 | entity kind created | |
| 8 | error text, if any | |

## Verified facts (added by the executor in plan 01-10)

| fact | value |
| --- | --- |
| administrator flag of the spike user | |
| TLS result over HTTPS | |
| HTTP reachable | |
| HTTPS reachable | |
