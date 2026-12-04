# Setting up mosaico-assist with Home Assistant

These steps were checked against Home Assistant 2026.11.x. Home Assistant's menus and labels
change between releases, so a button may sit somewhere else on yours. They take a freshly
installed device (see the install steps in [README.md](../README.md)) to "press the AI button,
say turn on the lamp". Addresses below are placeholders in angle brackets; use your own.

## 1. Before you start

You need the device installed (the Vibe Mode install takes several minutes; do not unplug it
meanwhile), a Home Assistant server on the same network as the device, and an Assist pipeline in
Home Assistant (Settings, Voice assistants). The device speaks and listens only through that
pipeline. Press the AI button once the face shows: v1 is push-to-talk, there is no wake word.

If it goes wrong: to enter Vibe Mode again, hold the AI button while pressing Reset.

## 2. Join the device to Wi-Fi

1. Easiest: join Wi-Fi from Vibe Mode before you install. In Vibe Mode, open **Settings**, pick
   your Wi-Fi and enter its password. Download Ideas needs Wi-Fi anyway, and mosaico-assist starts
   on the same network after it installs.
2. If mosaico-assist starts without Wi-Fi, it opens its own set-up network instead. Join it from
   your phone and follow the on-device set-up to pick your Wi-Fi and enter its password; the
   device restarts and joins your network.
3. Note the device's address (your router's client list shows it): you need it for the device web
   page, for example `http://<device-ip>`.

What the device shows: the face, then a reconnecting message until Wi-Fi is up.
If it goes wrong: re-enter the Wi-Fi name and password from the set-up network; the device stays on it until it joins.

## 3. Create a user and a token in Home Assistant

1. Settings, People, Users, Add user. Make a **normal user, not an administrator**, for example
   named `mosaico`.
2. Log in as that user, open its profile (bottom left), Security, and create a long-lived access
   token. Copy it once; Home Assistant never shows it again.

The device warns when the token belongs to an administrator. The token stays on the device and is
never shown again; the web page only says that a token is set.
If it goes wrong: the token field of the device page says "No token" until you save one.

## 4. Expose entities to Assist

Settings, Voice assistants, Expose. Expose only the lamps and other entities you want the device
to control. What is exposed to Assist is exactly what the on-device agent can see and ask Home
Assistant to do, so keep the list short and leave out locks, garage doors and alarm panels.

For the demo, expose one lamp and give it a name you can say, for example "lamp".
If it goes wrong: an entity that is not exposed is answered with "not aware of any device".

## 5. Check your Assist pipeline

Settings, Voice assistants. Pick the pipeline the device should use. Both MP3 and WAV text to
speech engines work (Piper is fine). The pipeline needs a speech-to-text engine and a
text-to-speech engine; a wake word is not needed.

If it goes wrong: with no speech-to-text engine the device page says there is no pipeline to use.

## 6. Add the MCP Server integration

The on-device agent reaches your home through the Model Context Protocol (MCP) Server
integration. Settings, Devices and services, Add integration, Model Context Protocol Server, and
choose the Assist API. The device uses only the endpoint `/api/mcp/assist` with the non-admin
token; it never uses `/api/mcp`.

If it goes wrong: without this integration the Assist answers still work, but the agent cannot
use Home Assistant tools. See [AGENT.md](AGENT.md) for what the agent can and cannot do.

## 7. Fill in the device web page

Open the device's address in a browser, then the Home Assistant section.

1. **Local address**: your Home Assistant address, for example `http://<home-assistant-ip>:8123`. Use an
   IP address if you can: a `.local` name may not resolve on the device, and then the satellite
   stays off.
2. **Long-lived access token**: paste the token from step 3.
3. Press **Test connection**. It reports the Home Assistant version and how many pipelines it
   found, or one specific reason (wrong token, wrong port, host not found, TLS problem).
4. **Assist pipeline**: pick the pipeline from step 5. **End-of-speech sensitivity**: Default,
   or Quick if the device cuts you off too late.
5. **Fallback brain**: Automatic, the ESP-Claw agent on this device (needs an LLM key on the
   LLM page), a listed Home Assistant agent, or Off. See [AGENT.md](AGENT.md).
6. Save Home Assistant settings.

What the device shows: it reconnects to Home Assistant with the new settings.
If it goes wrong: a Remote address (for example Home Assistant Cloud) is saved separately and
the token is asked for again for a new address; "Address to use" says which one the device uses.
The web page has no login: anyone on your network can open it, so keep the device on a trusted
network.

## 8. Adopt the device as an Assist satellite (Wyoming)

1. In Home Assistant open Settings, Devices and services. The device is found by itself as a
   Wyoming device named `Mosaico Assist` followed by four characters. Press Add and confirm.
2. An Assist satellite entity appears, and the page's Assist satellite block changes from
   "Waiting" to "Added in Home Assistant". Timers and announcements need this entity.
3. If the field stays empty, paste the entity id of the satellite into **Assist satellite entity
   in Home Assistant** by hand and save. That is the fallback.

If it goes wrong: only one host may connect, and the satellite answers only the Local address.
Enter the Local address as an IP address, not a `.local` name, if the block says "Not running".

## 9. Say it: "turn on the lamp"

Press the AI button briefly. The device plays a chime and the face shows listening. Say "turn on
the lamp". Stop talking: the face shows thinking, then speaking while the reply plays, and the
lamp switches. Press the AI button again while it speaks, or tap the screen while it thinks, to
cancel.

What the device shows: your words and Home Assistant's answer on the screen.
If it goes wrong: silence after the press ends with "Didn't hear anything". A request Home
Assistant does not recognise goes to the fallback brain you chose; with none set the device
shows "No fallback brain set".

## 10. Timers and announcements

Say "set a timer for one minute". A countdown chip shows over the face; tap it to see the list.
At zero the screen shows the name and a tone repeats until you press the AI button or tap the
screen. To announce something, run `assist_satellite.announce` on the satellite entity in
Developer tools, Actions, with a `message`. Details are in [HA-BENCH.md](HA-BENCH.md).

If it goes wrong: timers need the satellite entity of step 8; at volume 0 the ring is visual only.

## 11. Questions: the helpers and the script

Home Assistant's own `assist_satellite.ask_question` does not work with a Wyoming satellite, so
two helpers and a script do it. Create two **Text** helpers (Settings, Devices and services,
Helpers, Create helper, Text), maximum length 255, with these exact entity ids:

- `input_text.mosaico_question`
- `input_text.mosaico_answer`

Create a script (Settings, Automations and scenes, Scripts, Add script, Edit in YAML) with the
id `mosaico_ask`:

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

Run `script.mosaico_ask` from Developer tools, Actions, with a prompt. The device speaks the
prompt, plays the listening chime and listens; the spoken answer is in the response as `answer`.

If it goes wrong: the ids are fixed, so one device per home. Prompts and answers are cut at 255
characters, and silence returns an empty answer.

## 12. Screen settings

On the device page, Screen block: **Dim the screen after** (default 2 minutes) and **Turn the
screen off after** (default 10 minutes). Off must be later than Dim. A touch, the AI button,
presence or a Home Assistant event wakes the screen; a tap on a dimmed or off screen only wakes
it and does nothing else.

If it goes wrong: set Off later than Dim; the page hint says so, and a screen that dims and never turns off is usually Off set to Never.

## 13. Presence: the occupancy helper and the camera switch helper

Presence needs a camera module in the **left slot** and is off by default. The device looks for a
face a few times a second, wakes the screen when someone walks up and tells Home Assistant
whether the room is occupied or clear. Camera images stay on the device; only the words occupied
and clear leave it.

Create two Toggle helpers (Settings, Devices and services, Helpers, Create helper, Toggle), or
change the ids in the page's Presence block:

- `input_boolean.mosaico_occupied`: the occupancy helper. The device turns it on when a face
  has been seen and off when none was seen for the clear delay (30 seconds to 10 minutes,
  default 2 minutes).
- `input_boolean.mosaico_camera`: the camera switch helper, only for **Let Home Assistant
  control it**. A `switch.` entity works too. While it is on the camera runs.

The Presence mode is Off (default), On, or Let Home Assistant control it. The device setting is
always in charge: Off on the device always wins.

If it goes wrong: the status line says "No camera module found in the left slot" or "Camera
could not start. Restart the device."

## 14. The camera asks on the device

The camera never starts because of a web page click or a Home Assistant change alone.

- When you pick On or Let Home Assistant control it, the page tells you the device will ask on
  its screen. The device then shows a prompt; the camera starts only after you tap **Allow** on
  the device.
- If you tap Deny or do not answer within 30 seconds, the answer is no, and the camera stays off.
  The page shows "Turned down on the device". To be asked again, set presence to Off and back on.
- Off resets consent. The grant you gave survives a reboot, so a device that already allowed the
  camera does not ask again. The first boot after an update with presence already on asks once.
- While the camera streams, a red dot shows on the screen.

If it goes wrong: pressing the AI button while the prompt is open answers Deny.
