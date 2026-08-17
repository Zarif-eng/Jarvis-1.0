"""Drive the voice daemon over its socket with a real model behind it.

The microphone half is exercised by the app; this covers everything after it,
which is where the latency lives. It answers one question: with a real model,
how long after end of speech does the first audio frame come back?

    ./.venv/bin/python -m jarvis.voice &
    ./.venv/bin/python voice_smoke_test.py

The daemon must already be running. Point it elsewhere with --host/--port.
"""

import argparse
import socket
import sys
import time

from jarvis.voice import protocol

TURNS = [
    # Stated first so the recall below has something to find, whatever the
    # database happened to contain beforehand.
    "my sister is Aisha",
    "who is my sister",
    "good morning",
    "what is the capital of France",
]


def read_frame(stream):
    line = stream.readline()
    if not line:
        raise SystemExit("daemon closed the connection")
    return protocol.decode(line)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=protocol.DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=protocol.DEFAULT_PORT)
    parser.add_argument("--gate", type=float, default=3.0,
                        help="phase 2 target, seconds from end of speech to first audio")
    args = parser.parse_args(argv)

    try:
        client = socket.create_connection((args.host, args.port), timeout=300)
    except OSError as exc:
        print("cannot reach the daemon at {}:{} ({})".format(args.host, args.port, exc))
        print("start it with:  ./.venv/bin/python -m jarvis.voice")
        return 2

    stream = client.makefile("rb")

    client.sendall(protocol.encode(protocol.hello("voice-smoke-test")))
    ready = read_frame(stream)
    if ready.get("type") == "error":
        # Almost always the app still running and holding the socket.
        print("refused: {}".format(ready.get("text")))
        print("quit JarvisVoice.app and try again.")
        return 2
    print("connected — {} (protocol v{})\n".format(
        ready.get("model"), ready.get("version")))

    results = []
    for text in TURNS:
        # Stand in for the microphone: pretend speech ended right now.
        endpoint_ms = int(time.time() * 1000)
        client.sendall(protocol.encode(protocol.utterance(text, endpoint_ms=endpoint_ms)))

        print('you>    "{}"'.format(text))
        spoken = []
        while True:
            frame = read_frame(stream)
            kind = frame.get("type")
            if kind == "speak":
                marker = "jarvis>" if frame["final"] else "filler>"
                print('{} "{}"'.format(marker, frame["text"]))
                spoken.append(frame)
            elif kind == "timing":
                first = frame["endpoint_to_first_audio_ms"] / 1000.0
                total = frame["endpoint_to_complete_ms"] / 1000.0
                tools = frame.get("tools") or []
                verdict = "PASS" if first <= args.gate else "FAIL"
                print("        first audio {:.2f}s  complete {:.2f}s  {}  [{}]\n".format(
                    first, total, "tools: " + ", ".join(tools) if tools else "no tools",
                    verdict))
                results.append((text, first, total, tools, verdict))
                break
            elif kind == "error":
                print("        error: {}\n".format(frame.get("text")))
                results.append((text, float("nan"), float("nan"), [], "ERROR"))
                break

    client.sendall(protocol.encode(protocol.bye()))
    client.close()

    print("=" * 68)
    print("{:<28} {:>11} {:>10} {:>7}".format("turn", "first audio", "complete", "gate"))
    for text, first, total, tools, verdict in results:
        print("{:<28} {:>10.2f}s {:>9.2f}s {:>7}".format(text[:28], first, total, verdict))

    passed = [r for r in results if r[4] == "PASS"]
    print("\n{}/{} turns inside the {:.0f}s gate".format(
        len(passed), len(results), args.gate))
    print("note: this is the brain only — the microphone adds the endpointing")
    print("      wait, and the speaker adds its own start-up, on top of these.")
    return 0 if len(passed) == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
