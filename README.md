# mosaico-assist

A Home Assistant voice satellite for the ESP-Mosaico, with an AI agent of its own. Press the AI
button, say "turn on the lamp", and Home Assistant answers. When Home Assistant has no command
for what you said, a fallback brain answers instead: the agent that runs on the device, or one of
your Home Assistant AI agents.

Built by Forged in Feathers Technology on [ESP-Claw](https://github.com/espressif/esp-claw) and
Espressif's ESP-Mosaico firmware.

## What you need

- An ESP-Mosaico (ESP32-S31 Vision Combo Kit). A camera module in the left slot is optional and
  only used for presence.
- A Home Assistant server on the same network (checked against 2026.11.x) with an Assist
  pipeline. The MCP Server integration is needed for the on-device agent.

## Install

Install it as a Mosaico Ideas item through Vibe Mode.

1. Put the device in Vibe Mode: hold the AI button while you press Reset.
2. Choose System Update and pick **mosaico-assist** from the Mosaico Ideas Center.
3. Wait. The install takes several minutes. Do not unplug the device while it runs.

mosaico-assist is an alternative firmware: it replaces Mosaico Claw. Vibe Mode stays in place, so
you can go back the same way. To recover a board that no longer starts, hold the AI button
while pressing Reset to enter Vibe Mode again.

## Quick start

Follow [docs/SETUP.md](docs/SETUP.md). It takes you from the freshly installed device to "press
the AI button, say turn on the lamp": Wi-Fi, a non-admin Home Assistant user and token, the
device web page, Assist pipelines, timers, questions and presence.

## Push-to-talk

v1 is push-to-talk: press the AI button, then speak. The device does not listen for anything
before the press. There is no wake word in this release; a wake word is a future item.

## What leaves the device

- Before you press the button, no microphone audio is sent anywhere.
- The audio of a turn goes only to your Home Assistant.
- When the on-device agent or a Home Assistant AI agent answers, your request goes to the
  language model provider you set up for it.
- Camera frames never leave the device. The camera starts only after you tap Allow on the device
  screen, and a red dot shows while it runs. Only the words occupied and clear are sent.
- The device web page has no login. Anyone on your network can open it and change settings,
  including the agent's safety switches. Keep the device on a network you trust.

See [docs/AGENT.md](docs/AGENT.md) for the details and the safety switches.

## Limits

- Push-to-talk only; no barge-in while the device speaks.
- One device per Home Assistant (the question helpers have fixed ids).
- On-screen text is ASCII only.
- Over `http://` the token crosses your network in clear text; use a network you trust, or
  `https://` with a publicly trusted certificate.
- The device log can contain entity names. Do not share a raw log.

## Licences

Our code is Apache-2.0. Third-party components and their open questions are listed in
[LICENSES.md](LICENSES.md) and [docs/THIRD-PARTY-NOTICES.md](docs/THIRD-PARTY-NOTICES.md).

## More

- [docs/SETUP.md](docs/SETUP.md): step-by-step Home Assistant setup
- [docs/AGENT.md](docs/AGENT.md): the fallback brain, safety switches and agent screens
- [docs/VOICE-LOOP.md](docs/VOICE-LOOP.md): how a voice turn works
- [UPSTREAM.md](UPSTREAM.md): what this fork pins and changes
