# Home Assistant bench procedure (spikes S3, S4, S5)

> This file is the bench record. New users: follow [SETUP.md](SETUP.md) instead.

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
   HA_HELPER_ENTITY the helper's entity id exactly as Home Assistant shows it (see below)
   HA_HELPER_NAME   mosaico test lamp
   HA_PIPELINE_ID   optional: the id of the pipeline to use
   ```

   Each line is `KEY=value` (no spaces around the equals sign). Create a helper of type
   *toggle* named `mosaico test lamp` and expose it to Assist, with that exact name and no
   alias. Home Assistant derives the entity id from the name (`input_boolean.` followed by
   the name in lower case with spaces turned into underscores, so the id ends in `_lamp`);
   copy the id from the helper's settings page into `HA_HELPER_ENTITY`. Plan 01-10 found that
   the first version of this document gave an id without the `_lamp` ending, which does not
   exist in Home Assistant (see the verified facts).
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
| 3 | exposed entities per domain (counts) | not given: the user stated a total of 145 and no per-domain split (recorded as the total, nothing invented) |
| 3 | locks, covers, alarms or garage doors exposed | not itemised; the user states that none of the 145 is sensitive (user statement, not verified by the executor; see the verified facts for what the test user can see) |
| 4 | `/api/mcp` available | yes (user: MCP Server enabled, endpoint available) |
| 4 | `/api/mcp/assist` available | unknown to the user; the executor found the route present (see the verified facts) |
| 5 | Home Assistant Core version | 2026.11.3 (user; matched by the version Home Assistant reported on authentication) |
| 5 | pipelines and engine kinds (speech-to-text, text-to-speech, conversation) | the user named none; read by the executor: 3 pipelines, all with Home Assistant Cloud for speech-to-text and text-to-speech and the built-in Home Assistant conversation agent, no wake word engine |
| 5 | prefer handling commands locally | off for the voice assistant (user); the executor read the flag on all 3 pipelines: off on 2 (including the preferred one), on for 1 |
| 5 | TLS trust type of the HTTPS endpoint | none: the user chose plain HTTP on the local address; no HTTPS endpoint is configured. Home Assistant Cloud exists and could provide a public-CA HTTPS address, but the user prefers local HTTP, so it is not used |
| 6 | device on the same LAN | same LAN but a different subnet from Home Assistant, joined by routing (user); the host PC is on Home Assistant's subnet |
| 7 | recorded or use TTS | use TTS (no audio recorded) |
| 8 | satellite discovered | yes (user), confirmed by Home Assistant's first probe reaching the fake satellite |
| 8 | satellite adopted | yes (user), confirmed by the run-satellite message |
| 8 | entity kind created | not stated by the user; read by the executor: 1 assist_satellite (state idle), 3 select, 2 number, 1 switch |
| 8 | error text, if any | none stated; none seen on the satellite side |

## Verified facts (added by the executor in plan 01-10)

| fact | value |
| --- | --- |
| administrator flag of the spike user | is_admin is false (and is_owner is false), from auth/current_user, the first request after authentication; an administrator token would have been refused by the client |
| certificate and TLS result over HTTPS | OPEN, not attempted: no HTTPS address is configured (user choice). No certificate type, TLS version or cipher was recorded and none is claimed. The HTTPS leg of D-07 stays open until the user supplies an HTTPS address or accepts the plain-HTTP result as final |
| HTTP reachable | yes: WebSocket authentication, the Home Assistant version read, pipeline reads and one states read succeeded over plain HTTP from the host PC |
| HTTPS reachable | not attempted (see above) |
| `/api/mcp` and `/api/mcp/assist` | both routes exist: GET answers 405 with an Allow header of OPTIONS and POST, with the token and without it. POST (initialize, tools/list) was not tried in this plan, so whether the Assist route accepts the non-admin token is still unmeasured, and the 405 does not show whether `/api/mcp` is closed to non-administrators |
| Home Assistant Core version | 2026.11.3 |
| pipelines | 3; all use Home Assistant Cloud for speech-to-text and text-to-speech and the built-in conversation agent; none has a wake word entity; prefer handling commands locally is on for 1 of the 3 (not the preferred one) |
| exposure record | written under the local-only directory after the administrator check, from the user's answers: 145 exposed in total, no per-domain split given, none sensitive per the user. Not verified by the executor |
| what the test user can see | 995 entities in 34 domains. Watched domains: 32 light, 96 switch, 2 climate, 1 lock, 1 input_boolean (the helper), no cover and no alarm panel. Visibility is not exposure, so this neither confirms nor contradicts the exposure answer; one lock is visible to the test user |
| helper entity id (problem) | the id in the local settings file does not exist in Home Assistant. Home Assistant derived the id from the name, ending in `_lamp`; that id exists, is the only input_boolean visible, and its friendly name equals the documented helper name. The guard therefore refuses at its first states read ("the helper is not in the states answer"), which is the correct fail-closed behaviour. The user must correct HA_HELPER_ENTITY in the settings file; the executor does not touch that file |
| state-diff guard on a no-op run | NOT confirmed against the real home: blocked by the helper id problem above. Run to completion once the settings file is corrected (re-run of the local script written in plan 01-10) |
| fake Wyoming satellite | discovered, adopted, 7 entities created; details in spikes/05-wyoming/README.md |

# Phase 4: satellite, timers, announcements and questions

This part is for the released firmware, not for the spike tools above. It needs nothing but
Home Assistant's own screens. Everything here is done by you in your Home Assistant; the device
never changes anything in your home by itself except what you ask it to (a question's answer
goes into one helper you create, and presence, if you turn it on, writes one occupancy helper).

## Adopt the device as an Assist satellite

1. In the device web page, section Home Assistant, check the **Local address**. The satellite
   answers only the host of that address (the Local address only: a Remote or Home Assistant
   Cloud address gives no satellite). Enter the Local address as an IP address
   (http:// followed by the address and :8123) if you can: a `.local` name may not resolve on the device,
   and then the satellite stays off. The Assist satellite block of the page says "Not running"
   until Wi-Fi is up and the address resolves.
2. In Home Assistant open Settings, Devices and services. The device is found by itself as a
   Wyoming device named `Mosaico Assist` followed by four characters. Press Add and confirm.
3. An Assist satellite entity appears. The page's Assist satellite block changes from "Waiting"
   to "Added in Home Assistant" and shows the entity it found. Timers need that entity (the
   device sends it with every request so Home Assistant knows where a timer belongs). If the
   field stays empty, paste the entity id of the satellite by hand and save: that is the fallback.
4. Only one host may connect: any other computer that opens port 10700 is closed at once. Two
   Home Assistants, or an address change that moves Home Assistant to another host, need the
   Local address changed first (the device notices within a minute).

If the connection test of the wizard fails, turn on debug logging for
`homeassistant.components.wyoming` and `homeassistant.components.assist_satellite` and read the
reason in Settings, System, Logs. Home Assistant's own URL or its ffmpeg being the cause is a
Home Assistant setting, not a device fault.

## Announcements

In Developer tools, Actions, run `assist_satellite.announce` on the satellite entity with a
`message` (or `media_id`). The device plays it and shows the Announcement layout. The device adds
no chime of its own, and Home Assistant's pre-announce chime does not reach a Wyoming satellite.
An announcement that arrives while you are talking or the device is answering waits and plays
after the answer; a press during an announcement stops it and does not start listening.

## Timers

Say "set a timer for one minute" (or "a two minute timer called pasta"). A countdown chip shows
over the face (up to three timers tracked; the soonest is shown with "+2" for more; tap the chip
to see the list). At zero the screen shows the name and a tone repeats until you press the AI
button or tap the screen (the press only stops it, it does not start listening). A timer that
reaches zero while you are talking rings after the answer. At volume 0 the ring is visual only.
It stops by itself after five minutes. Timers that were created while the device was offline are
not seen. "Add a minute to the pasta timer" updates the chip.

## Asking the device a question

Home Assistant's own `assist_satellite.ask_question` does not work with a Wyoming satellite, so
a small helper and script do it. Create two **Text** helpers (Settings, Devices and services,
Helpers, Create helper, Text), maximum length 255, with these exact entity ids:

- `input_text.mosaico_question`
- `input_text.mosaico_answer`

Create the script (Settings, Automations and scenes, Scripts, Add script, three dots, Edit in
YAML) with the id `mosaico_ask`:

```yaml
mosaico_ask:
  alias: Ask the Mosaico
  mode: single
  fields:
    prompt:
      description: What the device says before it listens
      example: Which room should I heat?
  sequence:
    - action: input_text.set_value
      target:
        entity_id: input_text.mosaico_answer
      data:
        value: "?"
    - action: input_text.set_value
      target:
        entity_id: input_text.mosaico_question
      data:
        value: "{{ prompt }}"
    - wait_template: "{{ not is_state('input_text.mosaico_answer', '?') }}"
      timeout: "00:01:00"
      continue_on_timeout: true
    - variables:
        result:
          answer: "{{ '' if is_state('input_text.mosaico_answer', '?') else states('input_text.mosaico_answer') }}"
    - action: input_text.set_value
      target:
        entity_id: input_text.mosaico_question
      data:
        value: ""
    - stop: Answered
      response_variable: result
```

Run it from Developer tools, Actions, `script.mosaico_ask` with a prompt. The device speaks the
prompt, plays the listening chime and listens like a button press; the spoken answer is in the
script's response as `answer`. If you stay silent the device says "Didn't hear anything" and the
answer is empty (the prompt is not repeated). With the microphone muted the prompt plays, nothing
is listened to and the answer is empty.

Limits: the helper ids are fixed, so **one device per home** (two devices would both answer one
question). Prompts and answers are cut at 255 characters. The prompt is spoken in the voice of
the Assist pipeline you chose on the page. At most two prompts wait; a third replaces the oldest,
which is answered empty. The prompt and the answer are never written to the device log.

## Screen settings and the sleep stages

The page's Screen block sets when the screen dims and when it turns off. Off must be later than
Dim. A touch, the AI button, presence or a Home Assistant event (an announcement, a ringing
timer, a question) wakes it; a tap on a dimmed or off screen only wakes it and does nothing else.

## Presence: wake the screen and tell Home Assistant who is home

Presence needs a camera module in the **left slot** of the Mosaico. The device looks for a face a
few times a second, wakes the screen when someone walks up (the eyes look up, no sound) and tells
Home Assistant whether the room is occupied or clear. Camera images are processed on the device
and are never stored or sent anywhere: only the words occupied and clear leave it.

Create these helpers in Home Assistant (Settings, Devices and services, Helpers, Create helper,
Toggle) with these exact entity ids, or change the ids in the page's Presence block:

- `input_boolean.mosaico_occupied`: the device turns it on when a face has been seen and off
  when none was seen for the clear delay.
- `input_boolean.mosaico_camera`: only for **Let Home Assistant control it**. A `switch.` entity
  works too. While it is on the camera runs; while it is off the camera is closed.

The page's Presence block has three modes:

| Mode | The camera |
|------|------------|
| Off (default) | Never opens. Nothing is detected or reported. |
| On | Runs all the time, and the occupancy helper is updated. |
| Let Home Assistant control it | Runs only while the camera switch is on in Home Assistant. |

The device setting is always the master. **Off on the device always wins**: switching the
Home Assistant helper on does nothing while the page says Off, and HA can start the camera only in
Let Home Assistant control. The first time you pick On or Let Home Assistant control the page asks
once, and then the device asks on its screen: the camera starts only after you tap Allow there
(30 seconds without an answer is a Deny). Changing the mode, the clear delay (30 seconds to 10 minutes, default 2
minutes) or Save applies at once, no restart.

While the camera streams, a **red dot** shows on the screen. It follows the camera itself: it
lights only after the stream really started and hides only after it really stopped. During a voice
turn the camera stream is stopped (the dot hides) and starts again, on fresh frames, when the turn
ends. The status chip on the page says Camera off, Camera on with the room clear or occupied,
Waiting for Home Assistant, No camera module found in the left slot, or Camera could not start
(restart the device).

For the bench, follow the live log (`iris logs --timeout 120`). Once a minute while presence runs
it prints `MAPRES` (counters of passes, faces and transitions) and `MADET n=<count> avg_ms=<n>
max_ms=<n>` (the time of the whole detection call). No image, box or score is ever logged. If the
log stops when the camera starts, the camera pins share the USB Serial/JTAG pins: use the fallback
named in the Phase 4 bench notes and record which log path carried the log.
