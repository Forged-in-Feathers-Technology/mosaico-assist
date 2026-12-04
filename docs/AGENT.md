# The fallback brain and the on-device agent

The device first asks Home Assistant. When Home Assistant has no command for what you said, a
second "brain" answers instead, and you choose which one. This page tells you how to pick it, how
to set up Home Assistant so the on-device agent gets only the access you want it to have, and what
the safety switches do and do not cover. For the basic set-up (address, token, pipeline) see
[VOICE-LOOP.md](VOICE-LOOP.md).

## When the agent answers

1. Every request is first tried with Home Assistant's built-in intent engine, whatever
   conversation agent your Assist pipeline uses. This changes what you may have seen in the first
   release: if your pipeline uses an AI agent, that agent no longer gets the first try. Home
   Assistant's own commands ("turn on the kitchen light") are answered quickly and without any AI.
2. Two answers hand the request to the fallback brain: "no command found" and "there is nothing
   called that". Home Assistant's other answers, such as "that did not work", are spoken exactly
   as Home Assistant said them, and the fallback brain is not asked about them.
3. A request Home Assistant does not recognise, for example "tell me a fun fact about owls", goes
   to the fallback brain. Home Assistant often reads a general question as a question about a
   device ("not aware of any device called ..."); that answer goes to the brain too. With no brain
   set up, or the on-device agent without a key, you hear Home Assistant's own sentence instead.
   Home Assistant matches loosely, so some questions you expect to reach the brain are still
   answered by Home Assistant.
4. The brain has 15 seconds to answer. The face shows a different thinking look and the response
   line shows who answered, `Agent` or `HA AI`, with up to two short lines for the Home Assistant
   tools the on-device agent used. Nothing extra is spoken while it works.
5. If the brain fails (no key, not reachable, too slow, nothing set), the device plays the error
   tone and shows one line on the screen, such as "No fallback brain set. Open the device web
   page." or "The agent took too long. Try again." Errors are shown, not spoken, and Home
   Assistant's "Sorry, I didn't understand" is never spoken.
6. A silent press ("Didn't hear anything") never reaches either brain.

Replies from either brain are kept to a few spoken sentences and cut at a sentence end if they
run long.

## Choose the fallback brain

On the device web page, section Home Assistant, the Fallback brain select has these choices:

- **Automatic.** Uses the pipeline's conversation agent when that is not Home Assistant's
  built-in one. Otherwise it uses the first agent Home Assistant lists other than the built-in
  one. Home Assistant's list does not say which agents are AI, so every agent that is not
  built-in counts. Automatic never uses the built-in agent, because that is the engine that just
  missed. If there is none, a miss shows "No fallback brain set".
- **ESP-Claw agent (on this device).** The agent that runs on the device. It uses the settings on
  the LLM page: preset (OpenAI, Qwen or a custom OpenAI-compatible address), model and API key.
  The Espressif trial provider is not offered for voice and is not used for it. Without a key a
  miss shows "Agent has no API key. Add one in the web page."
- **A listed Home Assistant agent.** Press Test connection first: the list appears after the test.
  The device keeps at most 8 listed agents. A saved agent that Home Assistant no longer lists is
  shown as "(not listed)". Saved through the API as brain `ha` with no agent, the device uses the
  first agent Home Assistant lists other than the built-in one (not the pipeline's agent, as
  Automatic would); if Home Assistant lists none, a miss shows "No fallback brain set".
- **Off.** A miss shows the error line, nothing else answers.

Changing the brain or the switches does not reconnect the device to Home Assistant.

## Set up Home Assistant for the agent

The on-device agent talks to Home Assistant through the Model Context Protocol Server
integration.

1. In Home Assistant, add the Model Context Protocol Server integration (Settings > Devices and
   services).
2. Use the dedicated user from the basic set-up and its long-lived token. The user must be a
   non-admin user. The device uses only the Assist endpoint, `/api/mcp/assist`, and never
   `/api/mcp`, which gives more than Assist and is for administrators by default. The device warns
   when the token you give it belongs to an administrator.
3. In Settings > Voice assistants > Expose, expose only the entities you want the agent to see and
   control. What is exposed to Assist is exactly what the agent can see (names, areas, domains and
   states, capped in size) and what it can ask Home Assistant to do. Keep the list short.
4. If you ever saved a list of enabled capability groups on the ESP-Claw configuration page, that
   list must include `cap_ha_tools`. A stored non-empty list hides the Home Assistant tools from the
   agent, which then cannot reach your home. A device that never saved such a list needs nothing.

The token stays on the device and is never given to the model.

## Safety switches

The Agent safety block on the web page has four switches. All are off by default.

| Switch | Covers |
| --- | --- |
| Allow locks | locking and unlocking locks |
| Allow alarm panels | arming and disarming alarm panels |
| Allow covers and garage doors | opening and closing covers, blinds and garage doors |
| Allow scripts, scenes, buttons and automations | scripts, scenes, buttons, `input_button` helpers and automations |

What they mean:

- Reads are always allowed. "Is the front door locked?" works with every switch off.
- The fourth switch exists because a script, scene, button or automation can do what a lock,
  alarm or cover switch forbids. With every switch off the agent cannot operate a lock, alarm panel
  or cover directly, and it cannot get there by running a script, pressing a button or helper, or
  enabling an automation either.
- A switch you turn on lets anyone within earshot of the device ask the agent to do that. The page
  warns you while any switch is on.
- With some switches on and others off, the agent can still use the allowed kinds through the
  general turn on and turn off tools. Some tools that name a kind directly (a cover-only open
  tool, or a script called by name) stay blocked until all four switches are on.
- A blocked request is reported on the screen and explained by the agent. It is never queued.
- A cancel does not undo an action the agent has already performed. If the lamp has already
  switched when you cancel, it stays switched.

These switches apply to the on-device agent only. When a Home Assistant AI agent answers, Home
Assistant's own Assist exposure decides what it can see and control, and the device adds no
filtering. Use Home Assistant's Expose list for that case.

The switches are a second layer, not the first. The device cannot see inside Home Assistant, so
these two cases are outside what it can block:

- Home Assistant automations that react to other exposed entities. If turning on a lamp
  triggers an automation that opens something, the device cannot tell.
- Switch-type entities that are wired to a lock or a garage opener. They look like ordinary
  switches to the device.

Do not expose such entities to the dedicated user.

The device web page has no login (it is unauthenticated): anyone on your network can open it and
change the switches, so it belongs on a network you trust. That includes the presence setting, but
a remote change can no longer start the camera by itself: the device asks on its own screen first,
and the camera starts only after you tap Allow there. The prompt waits 30 seconds; no answer counts
as Deny, and the camera then stays off until presence is set to Off and back on. Off resets the
consent. While the camera runs a red dot shows on the screen, and no image leaves the device.

## What the agent cannot do

- Telegram, QQ, Feishu and WeChat channels, image inspection, camera and image Lua modules and
  arbitrary web fetch are compiled out of this firmware, and vision is forced off. Turning any of
  them back on needs a rebuild of the firmware, not a setting. As a result the vendor WeChat
  binding screen and the Camera app's QR, colour and motion recognition do nothing in this
  firmware; the viewfinder and photo capture are unchanged.
- The Model Context Protocol server capability (which would let other tools on your network use
  the device's tools) is compiled in but never started in this firmware. An opt-in may come in a
  later release.
- A spoken request reaches only the Home Assistant tools, web search and the screen (see "Agent
  screens"). It cannot run Lua or skills, and it has no free drawing. Web chat and the console can
  run Lua and skills.
- Nothing from a voice conversation is stored. A follow-up ("and tomorrow?") works for about three
  minutes and is kept in memory only, so a reboot forgets it.
- ESP-Claw's own core writes the arguments and results of tool calls to the device's serial log,
  so entity names can appear there. Do not share a raw device log with anyone you would not show
  your Home Assistant to.

## Agent screens

The agent can put a short screen on the display. Ask for it by voice or in the web chat ("show me
the shopping list on the screen", "put the living room temperature on a gauge"). It chooses one
of five built-in screen kinds and fills in the content; it never draws, and it cannot pick colours,
sizes, positions or fonts:

- `text`: a short message, up to 280 characters.
- `list`: up to 6 rows, each with a label and an optional value.
- `number`: one value on a gauge, with an optional unit, label and range.
- `chart`: a line of 2 to 24 numbers, with the lowest and highest value at the side.
- `homie`: Homie, the agent's face, with a caption of up to 84 characters.

A screen has an optional title and footer and stays for 60 seconds by default, up to 5 minutes
when the agent asks for longer. A thin bar at the bottom runs down as the time passes. A press of
the button or a tap on the screen returns to the face at once. A screen asked for during a spoken
answer appears when the answer starts, and its time starts when the answer ends. If something more
important is on the display (a ringing timer, an announcement), the agent is told so and no screen
is drawn.

Every agent screen carries a small Homie mark in the title row, on every kind, so it is always clear
that the agent drew it and not the device or Home Assistant. Numbers and the chart's axis labels are
formatted by the device, not by the model. The screen content is held in memory only and is gone
when the screen closes.

The capability behind this is `cap_screen`, with one tool, `screen_show`. It is the one native
capability added to the voice channel. The voice allow list therefore has three groups:
`cap_ha_tools`, `cap_web_search` and `cap_screen`. The screen is read-only output: it cannot
change anything in your home and it sees nothing the agent could not already say aloud, so it is
safe to allow on voice. No free drawing, Lua or skills are available on voice. If you saved your
own list of enabled capability groups on the configuration page, add `cap_screen` to it, or the
agent cannot show a screen.

## Shared agent

Voice requests and the device's web chat use the same agent. A long web-chat request can delay a
voice request, even into the 15 second limit. The device runs one voice turn at a time.

## HTTPS

The voice loop works over `https://` with a publicly trusted certificate. For the agent's Home
Assistant tools over `https://`, HTTPS not tested: the optional HTTPS leg of the Phase 3 hardware
checkpoint (2026-11-29) was not run, and every agent tool call there used the plain `http://`
address. Treat the tools over `https://` as unverified and use the local `http://` address.
