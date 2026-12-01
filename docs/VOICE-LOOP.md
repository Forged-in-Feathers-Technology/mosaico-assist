# Talking to Home Assistant from the Mosaico

Press the AI button to talk. The device sends what you say to the Assist pipeline you chose in
your Home Assistant, shows your request and Home Assistant's answer on the screen, and plays
the spoken reply. It does not listen for a wake word in this release, and it sends no audio
unless you press the button.

## Set up

1. In Home Assistant, create a dedicated user for the device. Make it a normal user, not an
   administrator, and expose to Assist only the entities you want the device to control. The
   device warns when the token you give it belongs to an administrator.
2. Open that user's profile and create a long-lived access token. Copy it once.
3. Join the device to your Wi-Fi (it starts its own set-up network the first time) and open the
   device web page, section Home Assistant.
4. Enter the Home Assistant address (an `http://` address with its port, or an `https://`
   address with a publicly trusted certificate, such as Home Assistant Cloud) and the
   token, then press Test connection. It reports the Home Assistant version and your pipelines,
   or one specific reason: wrong token, wrong port, host not found, or the TLS problem.
5. Pick the Assist pipeline to use (MP3 and WAV text-to-speech such as Piper both work) and a
   sensitivity: Default, or Quick if the device cuts you off too late. Save.

Every request is first tried with Home Assistant's built-in intent engine, whatever
conversation agent the pipeline you picked uses. If your pipeline uses an AI agent, that agent no
longer gets the first try.

When Home Assistant has no command for what you said, a fallback brain can answer. To choose it
and to set up the on-device agent, see [AGENT.md](AGENT.md).

The token is stored on the device and never shown again: the page and `GET /api/ha` only say
that a token is set.

The page keeps two addresses, Local and Remote (for example your home address and a Home
Assistant Cloud address), and one token for both. "Address to use" picks the one the device
connects to; switching between the two keeps the token, and the device never switches on its
own. Test connection tests the address you last edited. Saving an address of a place you have not
saved before asks for the token again, so the token is only ever sent to addresses it was saved
with. A device that saved a single address before this change moves it into Local on first boot.

## Use

- A short press of the AI button (under one and a half seconds) starts a turn: it plays a chime and
  the face shows listening. Say what you want, for example "turn on the kitchen light". Stop
  talking and the face shows thinking, then speaking while the reply plays. A long hold on the
  button does nothing.
- Tap the screen while it is thinking, or press the AI button while it is speaking, to cancel.
- Swipe up from the very bottom edge of the screen for the control strip: mute the microphone
  (a muted turn is cancelled) and set the volume. The volume is kept across a reboot; mute is
  not, and comes back off.
- Silence after a press ends with "Didn't hear anything"; a turn longer than 20 seconds is cut
  with "That took too long".
- If Wi-Fi or Home Assistant drops, the face says what is being reconnected and reconnects on
  its own when it returns.
- To enter Vibe Mode, hold AI while pressing Reset, as before.

## What it cannot do

- A cancel cannot undo an action Home Assistant has already performed. If the lamp has already
  switched when you cancel, it stays switched.
- Over `http://` the token crosses your network in cleartext. Use it on a network you trust, or
  use `https://`.
- `https://` needs a publicly trusted certificate, and only TLS 1.2 is supported. This build does
  not check certificate dates.
- `.local` names work only on the same network segment as the device.
- On-screen text is ASCII only: accented and other characters in Home Assistant's text are
  replaced by plain equivalents or dropped.
- The device listens only after a press. There is no wake word and no barge-in in this release.
- Face animation is measured at a median of 24 frames per second by the device's own counter,
  below the 30 frames per second target, and some measurements are still open (see
  `docs/evidence/phase2/README.md`).

## HTTPS

HTTPS is supported. It was tested against Home Assistant Cloud: Test connection, and eight turns
over `wss` of which the four not cancelled by the user's own presses produced spoken replies, with no
TLS memory error. Opening the TLS session costs about 7 KB of internal memory in total on the
device (`tls.pre` to `tls.post` 216 bytes plus the websocket handshake 6,880 bytes), and the
largest free block did not shrink.

## Privacy

With no press, the device sends no microphone audio. The device log check (`MAPRIV`) after five
minutes of idle time shows no capture opened and no audio frame sent. A network capture that
confirms this from outside the device is still outstanding; see the evidence page.

## Announcements, questions and timers (Phase 4)

Home Assistant can start things on the device without a press. They join the same loop, and
they are ordered so nothing you are saying is cut off.

- **Priority (D-17):** a voice turn outranks a ringing timer, which outranks an announcement,
  which outranks an agent screen. A lower item waits; an agent screen that is preempted is
  dropped and the face returns.
- **Announcements:** `assist_satellite.announce` reaches the device over the Wyoming satellite.
  An announcement that arrives during a turn waits and plays right after the answer (D-02).
  The device plays no chime of its own (D-01). A press while it plays stops it and does not start
  listening.
- **Questions (D-21):** a script writes a prompt into a helper; the device speaks it through the
  same text-to-speech path, then opens the microphone exactly as a press would (D-03, so the
  rule that no audio is captured before a trigger still holds: Home Assistant asked, and the
  face and chime say so). The answer goes into a second helper. Silence ends the turn as
  "Didn't hear anything" and returns an empty answer (D-04). See [HA-BENCH.md](HA-BENCH.md) for
  the script.
- **Timers:** a timer set by voice is kept by Home Assistant and shown by the device. At zero it
  rings; a ring that comes due during a turn waits until the answer ends. A press while it rings
  only stops it (D-08). At volume 0 the ring is visual only: the ring view shows and no tone plays.

The device still starts no turn on its own: an announcement or a ring never opens the microphone.
Only a question does, and only after its prompt has played, and never while the microphone is muted.
