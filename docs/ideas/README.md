# mosaico-assist

A Home Assistant voice satellite for the ESP-Mosaico, with an AI agent of its own. Press the AI
button, say "turn on the lamp", and Home Assistant answers. When Home Assistant has no command
for what you said, a fallback brain answers instead: the agent that runs on the device, or one of
your Home Assistant AI agents.

Built by Forged in Feathers Technology on ESP-Claw and Espressif's ESP-Mosaico firmware.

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

## After the install

1. On first start the device opens its own set-up network. Join it from your phone and pick your
   Wi-Fi.
2. In Home Assistant, make a normal user (not an administrator) and create a long-lived access
   token for it.
3. Open the device web page at the device's address, enter your Home Assistant address and the
   token, press Test connection, pick your Assist pipeline and save.
4. Press the AI button once the face shows, and say "turn on the lamp".

The full step-by-step guide, with Assist pipelines, timers, questions and presence, is in the
`docs/SETUP.md` file of the project source.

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

## Limits

- Push-to-talk only; no barge-in while the device speaks.
- One device per Home Assistant (the question helpers have fixed ids).
- On-screen text is ASCII only.
- Over `http://` the token crosses your network in clear text; use a network you trust, or
  `https://` with a publicly trusted certificate.
- The device log can contain entity names. Do not share a raw log.

## Licence

Our code is Apache-2.0. Third-party components keep their own licences.

<!-- machine-assisted: the Chinese text below is a machine translation of the English above.
It must be reviewed by a Chinese reader before the listing is published. -->

## 中文（机器辅助翻译，发布前需审校）

mosaico-assist 是适用于 ESP-Mosaico 的 Home Assistant 语音助手，并带有设备端 AI 代理。按下 AI 按钮，
说“打开台灯”，由 Home Assistant 回答。当 Home Assistant 没有对应的命令时，由备用大脑回答：设备上运行的代理，
或您的某个 Home Assistant AI 代理。

### 安装

通过 Vibe Mode 作为 Mosaico Ideas 项目安装。

1. 让设备进入 Vibe Mode：按住 AI 按钮的同时按下 Reset。
2. 选择 System Update，在 Mosaico Ideas Center 中选择 **mosaico-assist**。
3. 请等待。安装需要几分钟，期间请勿拔掉设备。

mosaico-assist 是替代固件，会取代 Mosaico Claw。Vibe Mode 会保留，您可以用同样的方式切换回去。

### 隐私

- 按下按钮之前，不会向任何地方发送麦克风音频。
- 一次对话的音频只会发送到您的 Home Assistant。
- 设备端代理或 Home Assistant AI 代理作答时，您的请求会发送到您为其设置的语言模型提供商。
- 摄像头画面不会离开设备。只有在您在设备屏幕上点按“允许”后摄像头才会启动，运行时会显示红点。
- 设备网页没有登录，网络内任何人都可以打开并更改设置。请将设备放在可信的网络中。
