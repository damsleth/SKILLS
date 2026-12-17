"""speakd: keeps Caramel-2 (English) and Phonon (Norwegian) warm and plays scripts of lines on the Mac speakers.

POST /say    {"lines":[{"text","voice","tone","lang"}], "gap":0.4, "interrupt":false} -> 202 {"job":n}
             lang "en" (default, Caramel-2) or "no" (Phonon 40m Norwegian; tone is ignored)
POST /render same body plus "out": "/abs/path.wav"; renders the lines into one file instead of playing,
             blocks until done -> 200 {"path","seconds"}
POST /stop   stop playback, clear the queue
GET  /status {"loaded","speaking","queued"}

/say streams: audio reaches the speakers in 320 ms chunks as the model makes
them, so the first sound comes a fraction of a second after the request. Only
/render uses best_of and full mastering. The model unloads after --idle seconds
without work and reloads on the next request; each model loads on its first line.

Run it with the Caramel-2 checkout's venv (with `ptts` installed for Norwegian);
CARAMEL_HOME (default ~/code/caramel-2) locates it.
"""

import argparse
import gc
import itertools
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import mlx.core as mx
import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

sys.path.insert(0, os.path.expanduser(os.environ.get("CARAMEL_HOME", "~/code/caramel-2")))
from caramel import SAMPLE_RATE, STYLES, VOICES, CaramelEngine  # noqa: E402

MAX_REQUEST_BYTES = 1_000_000
MAX_LINES = 200
MAX_LINE_CHARS = 1000
PHONON_MODEL = "hf://gradium/phonon-40m-no"
# launchd has no HF token for the gated repo, so read the cache setup.md fills from a logged-in shell.
os.environ.setdefault("HF_HUB_OFFLINE", "1")
PHONON_VOICES = {"caramel-2-female": "Hanne", "caramel-2-male": "Morten"}
PHONON_EDGE = 16  # input samples of context the streaming resampler keeps on each side of a chunk
TMP = Path(tempfile.gettempdir()) / "speakd"
# launchd's PATH lacks Homebrew, hence the fallback.
FFPLAY = [shutil.which("ffplay") or "/opt/homebrew/bin/ffplay", "-nostats", "-nodisp", "-autoexit", "-loglevel", "error",
          "-f", "f32le", "-sample_rate", str(SAMPLE_RATE), "-ch_layout", "mono", "-i", "-"]
# shortcut: one fixed gain lifts raw vocoder output (about -20 LUFS) to near the -16 LUFS /render masters to;
# master per line if loudness drifts audibly between lines.
GAIN = {"en": 10 ** (4 / 20), "no": 10 ** (5 / 20)}  # Phonon's raw output is about -23 dBFS RMS, 3 dB quieter


def log(msg: str):
    print(f"{time.strftime('%H:%M:%S')} {msg}", file=sys.stderr, flush=True)


class Speaker:
    def __init__(self, idle: float):
        self.idle = idle
        self.jobs = queue.Queue()   # (epoch, job, lines, gap, best_of, render); render None means play
        self.lock = threading.Lock()
        self.epoch = 0
        self.pending = 0            # jobs accepted and not yet fully played
        self.ids = itertools.count(1)
        self.engine = None
        self.phonon = None
        self.player = None
        TMP.mkdir(parents=True, exist_ok=True)
        threading.Thread(target=self._generate_loop, daemon=True).start()

    def say(self, lines, gap: float, interrupt: bool) -> int:
        if interrupt:
            self.stop()
        with self.lock:
            job = next(self.ids)
            self.pending += 1
            self.jobs.put((self.epoch, job, lines, gap, 1, None))
        return job

    def render(self, lines, gap: float, best_of: int, out: Path) -> float:
        done, result = threading.Event(), {}
        with self.lock:
            self.jobs.put((self.epoch, next(self.ids), lines, gap, best_of, (out, done, result)))
        done.wait()
        if "error" in result:
            raise RuntimeError(result["error"])
        return result["seconds"]

    def stop(self):
        with self.lock:
            self.epoch += 1
            self.pending = 0
            while not self.jobs.empty():
                render = self.jobs.get_nowait()[5]
                if render:  # release the waiting /render request
                    render[2]["error"] = "stopped"
                    render[1].set()
            if self.player and self.player.poll() is None:
                self.player.kill()

    def status(self) -> dict:
        return {"loaded": self.engine is not None or self.phonon is not None, "speaking": self.pending > 0, "queued": self.jobs.qsize()}

    # MLX arrays belong to the thread that made them, so this thread alone loads, runs and frees the models.
    def _generate_loop(self):
        last_used = time.monotonic()
        while True:
            try:
                epoch, job, lines, gap, best_of, render = self.jobs.get(timeout=5)
            except queue.Empty:
                if (self.engine is not None or self.phonon is not None) and time.monotonic() - last_used > self.idle:
                    self.engine = self.phonon = None
                    gc.collect()
                    mx.clear_cache()
                    log(f"unloaded after {self.idle:.0f}s idle, active memory {mx.get_active_memory() / 1e9:.2f} GB")
                continue
            if not render:
                self._play(epoch, job, lines, gap)
                last_used = time.monotonic()
                continue
            parts = []
            for i, line in enumerate(lines):
                if epoch != self.epoch:
                    break
                try:
                    if line["lang"] == "no":
                        t0 = time.perf_counter()
                        wav = self._phonon().synth(line["text"], voice=PHONON_VOICES[line["voice"]])
                        wav = np.clip(resample_poly(wav, 2, 1) * GAIN["no"], -1, 1).astype(np.float32)
                        dur, took = len(wav) / SAMPLE_RATE, time.perf_counter() - t0
                        parts.append(wav)
                    else:
                        path, dur, took = self._caramel().generate(
                            line["text"], voice=line["voice"], style=line["tone"],
                            best_of=best_of, output=TMP / f"{job}-{i}.wav")
                        parts.append(sf.read(str(path), dtype="float32")[0])
                        path.unlink()
                    log(f"job {job} line {i + 1}/{len(lines)} ({line['lang']}): {dur:.1f}s audio in {took:.1f}s")
                except Exception as exc:
                    log(f"job {job} line {i + 1} failed: {exc}")
            self._write_render(render, parts, gap, epoch != self.epoch)
            last_used = time.monotonic()

    def _caramel(self):
        if self.engine is None:
            t0 = time.perf_counter()
            self.engine = CaramelEngine()
            log(f"caramel loaded in {time.perf_counter() - t0:.1f}s")
        return self.engine

    def _phonon(self):
        if self.phonon is None:
            import ptts  # only Norwegian needs it
            t0 = time.perf_counter()
            ptts.set_num_threads(4)  # the one-thread-per-core default is slower for a single stream
            self.phonon = ptts.TTS(PHONON_MODEL, lang="no")
            log(f"phonon loaded in {time.perf_counter() - t0:.1f}s")
        return self.phonon

    def _stream_phonon(self, line: dict):
        """Yield Phonon's 24 kHz chunks resampled to 48 kHz. Each chunk is filtered with PHONON_EDGE samples of
        its neighbours so chunk joints do not click; the last PHONON_EDGE input samples wait for the next chunk."""
        ctx, hold = np.zeros(PHONON_EDGE, np.float32), np.zeros(0, np.float32)
        with self._phonon().stream(line["text"], voice=PHONON_VOICES[line["voice"]]) as audio:
            for chunk in audio:
                x = np.concatenate([hold, chunk])
                if len(x) <= PHONON_EDGE:
                    hold = x
                    continue
                done, hold = x[:-PHONON_EDGE], x[-PHONON_EDGE:]
                y = resample_poly(np.concatenate([ctx, done, hold]), 2, 1)
                yield y[2 * len(ctx):2 * (len(ctx) + len(done))].astype(np.float32)
                ctx = done[-PHONON_EDGE:] if len(done) >= PHONON_EDGE else np.concatenate([ctx, done])[-PHONON_EDGE:]
        yield resample_poly(np.concatenate([ctx, hold]), 2, 1)[2 * len(ctx):].astype(np.float32)

    def _stream(self, line: dict):
        """Yield samples in 320 ms chunks. engine.stream() fixes 7 steps and the normal tone;
        this is the same loop at generate()'s defaults, so it speaks the same take as best_of=1."""
        if line["lang"] == "no":
            return (yield from self._stream_phonon(line))
        e, state, pending = self._caramel(), {}, []
        for patch in e._patches(line["text"], line["voice"], 697, 16, line["tone"], "cosine125_180"):
            pending.append(patch)
            if len(pending) == 2:
                yield e.vocoder.decode(mx.concatenate(pending, axis=1), state)
                pending.clear()
        if pending:
            yield e.vocoder.decode(pending[0], state)

    def _play(self, epoch: int, job: int, lines, gap: float):
        """Stream a job into one ffplay; writes block once ffplay holds about a second, which paces generation."""
        with self.lock:
            if epoch != self.epoch:
                return
            self.player = player = subprocess.Popen(FFPLAY, stdin=subprocess.PIPE, bufsize=0)
        silence = np.zeros(int(gap * SAMPLE_RATE), dtype=np.float32).tobytes()
        try:
            for i, line in enumerate(lines):
                if i:
                    player.stdin.write(silence)  # covers the next line's prefill
                t0, first, samples = time.perf_counter(), None, 0
                try:
                    for chunk in self._stream(line):
                        if epoch != self.epoch:
                            raise BrokenPipeError
                        player.stdin.write(np.clip(chunk.reshape(-1) * GAIN[line["lang"]], -1, 1).astype(np.float32).tobytes())
                        first = first or time.perf_counter() - t0
                        samples += chunk.size
                except BrokenPipeError:
                    raise
                except Exception as exc:
                    log(f"job {job} line {i + 1} failed: {exc}")
                    continue
                log(f"job {job} line {i + 1}/{len(lines)} ({line['lang']}): {samples / SAMPLE_RATE:.1f}s audio, "
                    f"first sound after {first or 0:.2f}s, done in {time.perf_counter() - t0:.1f}s")
            player.stdin.close()
            player.wait()
        except BrokenPipeError:  # stop() killed the player, or ffplay died
            if epoch == self.epoch:
                log(f"job {job}: player exited early ({player.poll()})")
            player.kill()
            player.stdin.close()
            player.wait()
        mx.clear_cache()
        with self.lock:
            if epoch == self.epoch:
                self.pending = max(0, self.pending - 1)

    @staticmethod
    def _write_render(render, parts, gap: float, stopped: bool):
        out, done, result = render
        try:
            if stopped or not parts:
                raise RuntimeError("stopped" if stopped else "no line rendered")
            silence = np.zeros(int(gap * SAMPLE_RATE), dtype=np.float32)
            wav = np.concatenate([x for p in parts for x in (silence, p)][1:])
            out.parent.mkdir(parents=True, exist_ok=True)
            sf.write(str(out), wav, SAMPLE_RATE, subtype="PCM_24")
            result["seconds"] = len(wav) / SAMPLE_RATE
            log(f"rendered {result['seconds']:.1f}s to {out}")
        except Exception as exc:
            result["error"] = str(exc)
        finally:
            done.set()


def parse_say(req: dict) -> tuple:
    lines = req.get("lines")
    if not isinstance(lines, list) or not 0 < len(lines) <= MAX_LINES:
        raise ValueError(f"lines must be a list of 1 to {MAX_LINES} items")
    out = []
    for ln in lines:
        text = str(ln.get("text", "")).strip() if isinstance(ln, dict) else ""
        voice = ln.get("voice", VOICES[0]) if isinstance(ln, dict) else None
        tone = ln.get("tone", "normal") if isinstance(ln, dict) else None
        lang = ln.get("lang", "en") if isinstance(ln, dict) else None
        if not 0 < len(text) <= MAX_LINE_CHARS:
            raise ValueError(f"each line needs text of 1 to {MAX_LINE_CHARS} characters")
        if voice not in VOICES:
            raise ValueError(f"voice must be one of {', '.join(VOICES)}")
        if tone not in STYLES:
            raise ValueError(f"tone must be one of {', '.join(STYLES)}")
        if lang not in ("en", "no"):
            raise ValueError("lang must be en or no")
        out.append({"text": text, "voice": voice, "tone": tone, "lang": lang})
    gap = float(req.get("gap", 0.4))
    best_of = int(req.get("best_of", 1))
    if not 0 <= gap <= 5 or not 1 <= best_of <= 4:
        raise ValueError("gap must be 0-5 seconds and best_of 1-4")
    return out, gap, bool(req.get("interrupt", False)), best_of


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code: int, obj: dict):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _local(self) -> bool:
        # Websites in the browser must not reach the speakers (CSRF, DNS rebinding).
        host = self.headers.get("Host")
        port = self.server.server_port
        return (host in (f"127.0.0.1:{port}", f"localhost:{port}")
                and self.headers.get("Origin") in (None, f"http://{host}"))

    def do_GET(self):
        if not self._local():
            return self._send(403, {"error": "local clients only"})
        if self.path == "/status":
            return self._send(200, self.server.speaker.status())
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._local() or self.headers.get_content_type() != "application/json":
            return self._send(403, {"error": "local JSON clients only"})
        if self.path == "/stop":
            self.server.speaker.stop()
            return self._send(200, {"ok": True})
        if self.path not in ("/say", "/render"):
            return self._send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length", 0))
            if not 0 < n <= MAX_REQUEST_BYTES:
                raise ValueError("empty or too large body")
            req = json.loads(self.rfile.read(n))
            lines, gap, interrupt, best_of = parse_say(req)
            out = Path(str(req.get("out", "")))
            if self.path == "/render" and not (out.is_absolute() and out.suffix == ".wav"):
                raise ValueError("out must be an absolute path ending in .wav")
        except (ValueError, TypeError, AttributeError) as exc:
            return self._send(400, {"error": str(exc)})
        if self.path == "/say":
            return self._send(202, {"job": self.server.speaker.say(lines, gap, interrupt)})
        try:
            seconds = self.server.speaker.render(lines, gap, best_of, out)
        except RuntimeError as exc:
            return self._send(500, {"error": str(exc)})
        self._send(200, {"path": str(out), "seconds": seconds})


def main():
    p = argparse.ArgumentParser(description="Caramel-2 and Phonon speech daemon.")
    p.add_argument("--port", type=int, default=7861)
    p.add_argument("--idle", type=float, default=600, help="Seconds without work before the models unload (default 600).")
    args = p.parse_args()
    if not os.access(FFPLAY[0], os.X_OK):
        sys.exit(f"speakd: {FFPLAY[0]} not found; brew install ffmpeg")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.speaker = Speaker(args.idle)
    log(f"listening on 127.0.0.1:{args.port}, unload after {args.idle:.0f}s idle")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
