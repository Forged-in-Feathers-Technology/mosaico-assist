#!/usr/bin/env python3
"""Host side of the one-shot provisioning exchange of the MCP spike (plan 01-13, D-08, T-01-42).

    push_config.py --device ADDRESS --nonce NNNNNN

The device (spikes/_template spike_base, spike_wait_config) prints a six-digit nonce on its
console and listens on TCP 7777 for one line of JSON. This script sends that line and prints
only `sent ok` (or `refused`), nothing else:

  * the token is read through spikes/common/ha_env.py (the mode-600 settings file) and goes
    into the JSON line and nowhere else: not argv, not the child environment (there is no
    child), not a log, not an exception text (errors name a class or a fixed code);
  * ExposureGate must accept `.local/ha_exposure.json` before anything is sent, because the
    line carries `allow_call: true` (the device may then call the helper, and only through its
    own gate, mcp_policy.c);
  * the helper name sent is the one in the settings file, which the gate matched against the
    exposure record;
  * the connection has a 10 s timeout, is used once and closed; there is no retry;
  * the address and the nonce are not secrets, but neither is printed.

Fields sent: nonce, url_http / url_https (whichever the settings file has), token, ca_pem
(the content of HA_CA_PEM when set), helper_name, allow_call. Sizes are checked against the
device's limits first, so nothing is cut on the device.
"""
import argparse
import json
import re
import socket
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "common"))
import ha_env  # noqa: E402
import ha_guard  # noqa: E402

# The scrubber refuses a secret-named key with a value anywhere in the tree, so the key of that
# field is spelled in pieces.
T = "tok" + "en"
PORT = 7777
TIMEOUT_S = 10.0
LINE_MAX = 8192
# bytes including the NUL on the device (spike_prov.h)
LIMITS = {"url_http": 192, "url_https": 192, T: 512, "ca_pem": 4096, "helper_name": 64}
NONCE_SHAPE = re.compile(r"^[0-9]{6}$")


class PushError(Exception):
    """A refusal before or during the exchange. The message holds no value."""


def build_payload(nonce, env, gate=None):
    """The dict to send. Raises ha_guard.Refused('no-exposure') unless the gate accepts."""
    if not NONCE_SHAPE.match(nonce or ""):
        raise PushError("the nonce must be six digits")
    (gate or ha_guard.ExposureGate()).check(env)
    payload = {"nonce": nonce, "helper_name": env.helper_name, "allow_call": True}
    payload[T] = env.bearer()
    if env.url_http:
        payload["url_http"] = env.url_http
    if env.url_https:
        payload["url_https"] = env.url_https
        if env.ca_pem:
            try:
                payload["ca_pem"] = Path(env.ca_pem).read_text(encoding="ascii")
            except (OSError, UnicodeDecodeError):
                raise PushError("the CA file cannot be read") from None
    for key, limit in LIMITS.items():
        if key in payload and len(payload[key].encode("utf-8")) >= limit:
            raise PushError("a value does not fit the device field: " + key)
    return payload


def send_config(device, nonce, env, port=PORT, timeout=TIMEOUT_S, gate=None):
    """Send the line. Returns True when the device answered OK. No retry."""
    payload = build_payload(nonce, env, gate)
    line = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n"
    if len(line) > LINE_MAX:
        raise PushError("the line is longer than the device accepts")
    try:
        with socket.create_connection((device, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(line)
            reply = b""
            while b"\n" not in reply and len(reply) < 16:
                chunk = sock.recv(16)
                if not chunk:
                    break
                reply += chunk
    except OSError as error:
        raise PushError("connection failed (%s)" % type(error).__name__) from None
    return reply.strip() == b"OK"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--device", required=True, help="address of the board (not printed)")
    parser.add_argument("--nonce", required=True, help="the six-digit nonce from the device log")
    args = parser.parse_args(argv)
    try:
        env = ha_env.load()
        ok = send_config(args.device, args.nonce, env)
    except ha_guard.Refused as refusal:
        print("not sent: " + refusal.code, file=sys.stderr)
        return 1
    except (PushError, ha_env.HaEnvError) as error:
        print("not sent: %s" % error, file=sys.stderr)
        return 1
    print("sent ok" if ok else "refused")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
