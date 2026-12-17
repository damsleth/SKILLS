# cj-tts setup

Needs a Mac with Apple Silicon, about 5 GB of free disk, `git`, `uv` and `ffmpeg` (`brew install uv ffmpeg`).

## 1. Caramel-2

```bash
CARAMEL_HOME="$HOME/code/caramel-2"
git clone https://github.com/naklecha/caramel-2.git "$CARAMEL_HOME"
cd "$CARAMEL_HOME"
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/hf download naklecha/caramel-2 config.json tokenizer.json model.safetensors vocoder.safetensors voices.safetensors --local-dir weights
```

A checkout elsewhere works when `CARAMEL_HOME` points to it, in the launchd agent below too.

## 1b. Phonon (Norwegian)

Norwegian runs on Gradium's [Phonon](https://github.com/gradium-ai/xn-ptts) 40m model through its `ptts` wheel (a Rust runtime, no PyTorch), installed into the same venv:

```bash
uv pip install --python "$CARAMEL_HOME/.venv/bin/python" ptts scipy
```

The model is gated (CC BY-NC 4.0, so non-commercial use only). Accept its terms at <https://huggingface.co/gradium/phonon-40m-no>, then log in with `"$CARAMEL_HOME/.venv/bin/hf" auth login`. speakd runs offline from the Hugging Face cache (launchd has no token), so download the model (about 160 MB) and the voices `Hanne` (`-v f`) and `Morten` (`-v m`) once from that logged-in shell:

```bash
"$CARAMEL_HOME/.venv/bin/python" -c 'import ptts; t = ptts.TTS("hf://gradium/phonon-40m-no", lang="no"); [t.synth("Hei.", voice=v) for v in ("Hanne", "Morten")]'
```

Without the package or the cached model, English still works and Norwegian lines fail in the log.

## 2. speakd as a launchd agent

Run from this skill folder. It starts at login, restarts if it dies, listens on `127.0.0.1:7861` and unloads the model after ten idle minutes (`--idle` seconds).

```bash
SKILL_DIR="$(pwd)"; CARAMEL_HOME="${CARAMEL_HOME:-$HOME/code/caramel-2}"
PLIST="$HOME/Library/LaunchAgents/no.damsleth.speakd.plist"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>no.damsleth.speakd</string>
  <key>ProgramArguments</key>
  <array><string>$CARAMEL_HOME/.venv/bin/python</string><string>$SKILL_DIR/speakd.py</string></array>
  <key>EnvironmentVariables</key><dict><key>CARAMEL_HOME</key><string>$CARAMEL_HOME</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/speakd.log</string>
</dict>
</plist>
EOF
# bootout returns before the old service is gone; bootstrap fails with error 5 until it is
launchctl bootout "gui/$(id -u)/no.damsleth.speakd" 2>/dev/null &&
  while launchctl print "gui/$(id -u)/no.damsleth.speakd" >/dev/null 2>&1; do sleep 0.2; done
launchctl bootstrap "gui/$(id -u)" "$PLIST"
ln -sf "$SKILL_DIR/speak" "$HOME/.local/bin/speak"
speak --status
```

`{"loaded": false, "speaking": false, "queued": 0}` means it is up; each model loads on its first line (Caramel-2 about a second, Phonon about three). Errors and per-line timings go to `~/Library/Logs/speakd.log`.

## HTTP API

Any local client can drive the daemon directly. Requests must use host `127.0.0.1:7861` or `localhost:7861`, carry no foreign `Origin`, and POST `Content-Type: application/json`; anything else gets 403, so web pages cannot reach the speakers.

- `POST /say` `{"lines":[{"text","voice":"caramel-2-female|caramel-2-male","tone","lang":"en|no"}],"gap":0.4,"interrupt":false}` → 202 `{"job":n}`; streams to the speakers through `ffplay` as it renders. `lang` defaults to `en` (Caramel-2); `no` uses Phonon, which maps the two voices to a female and a male Norwegian voice and ignores `tone`
- `POST /render`: the same body plus `"out": "/abs/path.wav"` and optional `"best_of": 1-4`; renders all lines into that file instead of playing, and answers when done → 200 `{"path","seconds"}`
- `POST /stop` → 200
- `GET /status` → `{"loaded","speaking","queued"}`
