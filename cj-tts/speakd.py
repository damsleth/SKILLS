"""speakd: keeps Caramel-2 warm and plays scripts of lines on the Mac speakers.

POST /say    {"lines":[{"text","voice","tone"}], "gap":0.4, "interrupt":false, "best_of":1} -> 202 {"job":n}
POST /render same body plus "out": "/abs/path.wav"; renders the lines into one file instead of playing,
             blocks until done -> 200 {"path","seconds"}
POST /stop   stop playback, clear the queue
GET  /status {"loaded","speaking","queued"}

Lines are generated one at a time and played as soon as each is ready, so the
next line renders while the current one plays. The model unloads after
--idle seconds without work and reloads (about a second) on the next request.

Run it with the Caramel-2 checkout's venv; CARAMEL_HOME (default ~/code/caramel-2) locates it.
"""

import argparse
import gc
import itertools
import json
import os
import queue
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

sys.path.insert(0, os.path.expanduser(os.environ.get("CARAMEL_HOME", "~/code/caramel-2")))
from caramel import SAMPLE_RATE, STYLES, VOICES, CaramelEngine  # noqa: E402

MAX_REQUEST_BYTES = 1_000_000
MAX_LINES = 200
MAX_LINE_CHARS = 1000
TMP = Path(tempfile.gettempdir()) / "speakd"


def log(msg: str):
    print(f"{time.strftime('%H:%M:%S')} {msg}", file=sys.stderr, flush=True)


class Speaker:
    def __init__(self, idle: float):
        self.idle = idle
        self.jobs = queue.Queue()   # (epoch, job, lines, gap, best_of, render); render None means play
        self.clips = queue.Queue()  # (epoch, path, gap); path None marks a job's end
        self.lock = threading.Lock()
        self.epoch = 0
        self.pending = 0            # jobs accepted and not yet fully played
        self.ids = itertools.count(1)
        self.engine = None
        self.player = None
        self.stopped = threading.Event()
        TMP.mkdir(parents=True, exist_ok=True)
        threading.Thread(target=self._generate_loop, daemon=True).start()
        threading.Thread(target=self._play_loop, daemon=True).start()

    def say(self, lines, gap: float, interrupt: bool, best_of: int) -> int:
        if interrupt:
            self.stop()
        with self.lock:
            job = next(self.ids)
            self.pending += 1
            self.jobs.put((self.epoch, job, lines, gap, best_of, None))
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
            self.stopped.set()
            if self.player and self.player.poll() is None:
                self.player.kill()

    def status(self) -> dict:
        return {"loaded": self.engine is not None, "speaking": self.pending > 0, "queued": self.jobs.qsize()}

    # MLX arrays belong to the thread that made them, so this thread alone loads, runs and frees the model.
    def _generate_loop(self):
        last_used = time.monotonic()
        while True:
            try:
                epoch, job, lines, gap, best_of, render = self.jobs.get(timeout=5)
            except queue.Empty:
                if self.engine is not None and time.monotonic() - last_used > self.idle:
                    self.engine = None
                    gc.collect()
                    mx.clear_cache()
                    log(f"unloaded after {self.idle:.0f}s idle, active memory {mx.get_active_memory() / 1e9:.2f} GB")
                continue
            if self.engine is None:
                t0 = time.perf_counter()
                self.engine = CaramelEngine()
                log(f"loaded in {time.perf_counter() - t0:.1f}s")
            parts = []
            for i, line in enumerate(lines):
                if epoch != self.epoch:
                    break
                try:
                    path, dur, took = self.engine.generate(
                        line["text"], voice=line["voice"], style=line["tone"],
                        best_of=best_of, output=TMP / f"{job}-{i}.wav")
                    log(f"job {job} line {i + 1}/{len(lines)}: {dur:.1f}s audio in {took:.1f}s")
                    if render:
                        parts.append(sf.read(str(path), dtype="float32")[0])
                        path.unlink()
                    else:
                        self.clips.put((epoch, path, gap))
                except Exception as exc:
                    log(f"job {job} line {i + 1} failed: {exc}")
            if render:
                self._write_render(render, parts, gap, epoch != self.epoch)
            else:
                self.clips.put((epoch, None, 0))
            last_used = time.monotonic()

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

    def _play_loop(self):
        while True:
            epoch, path, gap = self.clips.get()
            if epoch != self.epoch:
                if path:
                    path.unlink(missing_ok=True)
                continue
            if path is None:
                with self.lock:
                    if epoch == self.epoch:
                        self.pending = max(0, self.pending - 1)
                continue
            with self.lock:
                if epoch != self.epoch:  # stop() landed after the check above
                    path.unlink(missing_ok=True)
                    continue
                self.stopped.clear()
                self.player = subprocess.Popen(["afplay", str(path)])
            self.player.wait()
            path.unlink(missing_ok=True)
            self.stopped.wait(gap)  # exact silence between lines; stop() cuts it short


def parse_say(req: dict) -> tuple:
    lines = req.get("lines")
    if not isinstance(lines, list) or not 0 < len(lines) <= MAX_LINES:
        raise ValueError(f"lines must be a list of 1 to {MAX_LINES} items")
    out = []
    for ln in lines:
        text = str(ln.get("text", "")).strip() if isinstance(ln, dict) else ""
        voice = ln.get("voice", VOICES[0]) if isinstance(ln, dict) else None
        tone = ln.get("tone", "normal") if isinstance(ln, dict) else None
        if not 0 < len(text) <= MAX_LINE_CHARS:
            raise ValueError(f"each line needs text of 1 to {MAX_LINE_CHARS} characters")
        if voice not in VOICES:
            raise ValueError(f"voice must be one of {', '.join(VOICES)}")
        if tone not in STYLES:
            raise ValueError(f"tone must be one of {', '.join(STYLES)}")
        out.append({"text": text, "voice": voice, "tone": tone})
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
            return self._send(202, {"job": self.server.speaker.say(lines, gap, interrupt, best_of)})
        try:
            seconds = self.server.speaker.render(lines, gap, best_of, out)
        except RuntimeError as exc:
            return self._send(500, {"error": str(exc)})
        self._send(200, {"path": str(out), "seconds": seconds})


def main():
    p = argparse.ArgumentParser(description="Caramel-2 speech daemon.")
    p.add_argument("--port", type=int, default=7861)
    p.add_argument("--idle", type=float, default=600, help="Seconds without work before the model unloads (default 600).")
    args = p.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.speaker = Speaker(args.idle)
    log(f"listening on 127.0.0.1:{args.port}, unload after {args.idle:.0f}s idle")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
