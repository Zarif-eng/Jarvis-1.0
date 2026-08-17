"""The butler voice, as a service.

Runs on its own because it has to. `mlx-audio` needs Python 3.12 and the rest
of Jarvis is written to 3.9 (macOS ships 3.9 and there is no Homebrew here), so
this cannot live in the same interpreter as the brain. It is also Apple Silicon
only, which settles where it runs: the Mac, wherever the brain happens to be.

That separation turns out to be what the multi-device requirement wanted
anyway. One machine holds the voice; every client — the Mac app today, the
iPhone later — receives finished audio and just plays it. A phone never runs a
1.7B model, and there is exactly one voice rather than a different one per
device.

    ./tts/.venv/bin/python tts/service.py            # 127.0.0.1:8770

    POST /speak  {"text": "..."}  ->  audio/wav

Model load is about 4.5s, so it loads once at startup and stays resident. Never
invoke this per utterance as a script.
"""

import argparse
import io
import json
import os
import re
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REFERENCE = os.path.join(HERE, "reference.wav")

# The exact transcript of reference.wav. Cloning aligns the audio against this,
# so any mismatch degrades the voice.
REFERENCE_TEXT = (
    "Good morning, sir. It is a quarter past eight, and the weather is rather "
    "disagreeable. Your first appointment has shifted to half past two. I have "
    "taken the liberty of rescheduling the car. The usual arrangements are in "
    "place for Thursday. Should you require anything further, you need only ask. "
    "I shall be just outside."
)

# 4-bit rather than bf16: measured 11.66s -> 5.93s on a typical sentence with no
# audible difference. The 0.6B model is *not* faster — the bottleneck is the
# reference encoding, not the transformer.
MODEL = "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-4bit"

# Do not shorten the reference. It is tempting — a 5s clip cuts a first
# sentence from 3.65s to 1.69s — but measured across varied phonetic content,
# every shortened reference became unstable: pitch spread went from 4.7Hz at
# 20s to 13.3Hz at 10s and 30.4Hz at 2s, and both 10s and 2s intermittently ran
# away, spending up to *three minutes* on a single sentence. The full reference
# is the only configuration that is reliably the same person.

# Roughly 12.5 audio tokens per second of speech, and no sane reply runs past a
# minute. This is the guard against the runaway above: without a ceiling a
# failure to emit a stop token hangs the assistant indefinitely, which is worse
# than a truncated sentence.
TOKENS_PER_SECOND = 12.5
MAX_SECONDS = 30
CHARS_PER_SECOND = 14.0


def token_budget(text):
    """A ceiling proportional to how long this text ought to take to say."""
    expected = len(text) / CHARS_PER_SECOND
    generous = min(expected * 3 + 4, MAX_SECONDS)
    return int(generous * TOKENS_PER_SECOND)


_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def sentences(text):
    """Split a reply for streaming, so the first sentence can be spoken while
    the rest is still being synthesised."""
    parts = [p.strip() for p in _SENTENCE.split((text or "").strip()) if p.strip()]
    return parts or ([text.strip()] if (text or "").strip() else [])


class Voice:
    """The model, loaded once. Not thread-safe — calls are serialised."""

    def __init__(self, model=MODEL, reference=REFERENCE, reference_text=REFERENCE_TEXT):
        from mlx_audio.tts.utils import load_model

        if not os.path.exists(reference):
            sys.exit("reference audio not found: {}".format(reference))
        self.reference = reference
        self.reference_text = reference_text
        started = time.time()
        self.model = load_model(model)
        self.load_seconds = time.time() - started
        self._lock = threading.Lock()

    def wav(self, text, seed=7):
        """Synthesise one utterance and return WAV bytes."""
        import mlx.core as mx

        with self._lock:
            mx.random.seed(seed)
            result = next(self.model.generate(
                text=text,
                ref_audio=self.reference,
                ref_text=self.reference_text,
                temperature=0.9, top_p=1.0, top_k=50,
                max_tokens=token_budget(text), lang_code="en",
            ))
            audio = np.array(result.audio, copy=False).astype(np.float32).squeeze()
            sample_rate = result.sample_rate

        peak = float(np.max(np.abs(audio))) or 1.0
        pcm = (audio / peak * 0.95 * 32767).astype(np.int16)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sample_rate)
            w.writeframes(pcm.tobytes())
        return buffer.getvalue(), len(pcm) / float(sample_rate)


def make_handler(voice, log):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # the default logger writes to stderr for every request

        def _send(self, code, body, content_type):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/health":
                body = json.dumps({"status": "ok", "model": MODEL}).encode()
                self._send(200, body, "application/json")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            if self.path != "/speak":
                self._send(404, b"not found", "text/plain")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                text = (payload.get("text") or "").strip()
            except (ValueError, TypeError) as exc:
                self._send(400, str(exc).encode(), "text/plain")
                return

            if not text:
                self._send(400, b"empty text", "text/plain")
                return

            started = time.time()
            try:
                audio, seconds = voice.wav(text)
            except Exception as exc:  # a bad utterance must not kill the service
                log("synthesis failed: {}: {}".format(type(exc).__name__, exc))
                self._send(500, str(exc).encode(), "text/plain")
                return

            elapsed = time.time() - started
            log('"{}" -> {:.2f}s audio in {:.2f}s ({:.2f}x)'.format(
                text[:50], seconds, elapsed, elapsed / (seconds or 1)))
            self._send(200, audio, "audio/wav")

    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(description="Jarvis butler voice service.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    def log(message):
        if not args.quiet:
            print("  {}".format(message), flush=True)

    print("Jarvis voice service — loading {}".format(args.model))
    voice = Voice(model=args.model)
    print("  loaded in {:.1f}s".format(voice.load_seconds))

    # Loading the weights is not the same as being ready: the first real
    # synthesis pays lazy initialisation on top, and on a machine under memory
    # pressure it also pays for paging the model back in. Do that here, where
    # nobody is waiting, rather than on the user's first question.
    started = time.time()
    try:
        voice.wav("Good morning, sir.")
        print("  warmed in {:.1f}s".format(time.time() - started))
    except Exception as exc:
        print("  warm-up failed ({}); first request will be slower".format(exc))

    server = ThreadingHTTPServer((args.host, args.port), make_handler(voice, log))
    print("  listening on {}:{}".format(args.host, args.port))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
