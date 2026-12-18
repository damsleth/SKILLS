# cj-tts setup

`speak`, `speak-reply`, the `speakd` daemon and the menu bar app come from the [cj-tts repo](https://github.com/damsleth/cj-tts). Needs a Mac with Apple Silicon and about 5 GB of free disk.

```bash
git clone https://github.com/damsleth/cj-tts.git "$HOME/code/cj-tts"
cd "$HOME/code/cj-tts"
```

Then follow that repo's README, "Setup": it installs Caramel-2 (English), optionally Phonon (Norwegian, a gated model the user must accept in a browser), and runs `make install`, which starts `speakd` as a launchd agent and links `speak` and `speak-reply` into `~/.local/bin`.

Check it:

```bash
speak --status
```

`"speaking": false` with a `"settings"` object means the daemon is up; each model loads on its first line. When the daemon does not answer, read `~/Library/Logs/speakd.log`: it has the errors, and for every job the caller and its first words.

The daemon's HTTP and event API is in the repo's `AGENTS.md`.
