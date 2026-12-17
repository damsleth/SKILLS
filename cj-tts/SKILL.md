---
name: cj-tts
description: Say text out loud on the Mac speakers with Caramel-2 (English) or Phonon (Norwegian), local text-to-speech models, via the bundled `speak` CLI. Use when the user says "say it", "read this to me", "out loud", "/cj-tts", or when another skill hands off something to be spoken (a briefing, a summary, a finished-job notice).
---

# cj-tts

`speak` sends lines to `speakd`, a local daemon that keeps the models loaded and streams the audio to the speakers while it renders. `speak` returns at once; the audio plays in the background, so continue with the task while it talks.

If `speak` is not on PATH, call it by path from this skill folder. If `speak --status` cannot reach the daemon, follow [references/setup.md](references/setup.md).

## First run: where it may play

`speak` reads `autoplay: all|headphones|none` from `~/.config/cj-skills/cj-tts.md`. When that file has no `autoplay:` line, ask the user once, before speaking, where speech may start playing by itself:

- **all**: any output device, speakers included.
- **headphones**: only when the current output is headphones (AirPods, any Bluetooth output, a wired headset); otherwise it is saved for later.
- **none**: never on its own; every line is saved and the user plays it by hand.

Append their answer as one `autoplay: <value>` line to that file (create it if missing; keep what is already there). Change it whenever the user asks.

When playback is not allowed, `speak` renders the lines to a file instead and prints `saved 42.0s: afplay '<path>'`. Put that `afplay` line in your reply, in a code block, so the user can play it. Saved files live in `~/Library/Caches/speak/` for seven days; `-o <file.wav>` saves to a chosen path instead, whatever the setting.

## Speaking

```bash
speak "One line, female voice, normal tone."
speak -v m -t thinking "One line, male voice."
speak - <<'EOF'
f|happy|Good morning. <p:200> It's Wednesday, December sixteenth.
m|serious|The release window closes at two thirty.
EOF
speak --stop          # silence, clear the queue
speak -i "..."        # interrupt whatever is playing
speak -o out.wav -    # render to a file, never play
speak -l no "Hei, dette er en test."   # Norwegian (Phonon), whole call
```

`speak` prints `playing on <device>` or the `saved …: afplay` line; the output tells you which happened.

Rows are `voice|tone|text`, or plain text that takes `-v`/`-t`. Voices `f` and `m`; tones `normal`, `thinking`, `happy`, `excited`, `serious`, `shout`. `-b 4` renders four takes per line and keeps the cleanest: about twice the time, for saved files only (live playback streams a single take). `-g` sets the exact silence between lines (default 0.4 s).

`-l en|no` sets the language of the whole call (default `en`). Norwegian lines go to Phonon, which ignores the tone; `-v f|m` picks a female or male Norwegian voice. Do not mix languages in one call: run one `speak` per language.

## Writing for the ear

The voice is a person talking, so write what a person would say, then pick a tone per line.

- **English by default; `-l no` for Norwegian.** Write the whole call in the language you pass. In English, translate the content and replace names and terms in other languages with words the voice can pronounce ("Grandpa", "the rescue corps").
- **Norwegian**: the model expands dates ("17. desember"), amounts ("250 kr") and URLs itself, but misreads times ("14:30"), percentages, spaced thousands and small bare numbers. Write those as words ("halv tre", "femten prosent", "to tusen fem hundre"). Pause hints and tones do not apply; use short sentences and `-g` for pauses.
- **One to three sentences per row.** Long rows cause most of the misread words; split them.
- **Numbers, dates and codes as words**: "two thirty", "December sixteenth", "ticket one two three four". Letters and digits misread about one time in ten, so spell out anything that must be heard exactly.
- **Pauses**: `<p:200>`, `<p:500>`, `<p:900>` are short, medium and long hints, with lengths that vary per take; other values are read as text. Use `-g` for exact gaps between rows.
- **Texture**: hesitations ("um,", "I... I think so") and a change of tone between rows make it sound alive; laughs and breaths come from the model unprompted.
- **Two voices** suit a dialogue or a split by topic (one for work, the other for everything else).
- **Plain text only.** Markdown, URLs, file paths and code are read character by character; describe them instead.

Speech is for interactive sessions: a scheduled or unattended run stays silent unless the user asked for sound there.

Live playback starts about a third of a second after `speak` for English (plus about a second when the model is cold) and almost at once for Norwegian (plus about four seconds when Phonon is cold) and keeps ahead of the voice from there. A saved file waits for the whole script: rendering runs at about 0.65× real time on an M-series Pro, so a one-minute briefing takes about forty seconds.

## Spoken replies

`speak-reply` says the lead of an agent's final reply out loud: the first paragraph, at most three sentences, with code, tables, links, paths and emoji dropped, and `-l no` when the text looks Norwegian. Stop hooks in Claude Code, Codex and omp run it. It does nothing unless `replies: on` is in `~/.config/cj-skills/cj-tts.md`, and skips turns that already spoke through VoiceMode `converse`. Hook setup: [references/replies.md](references/replies.md).
