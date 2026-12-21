---
name: cj-tts
description: Say text out loud on the Mac speakers with Caramel-2 (English) or Phonon (Norwegian), local text-to-speech models, via the `speak` CLI. Use when the user says "say it", "read this to me", "out loud", "/cj-tts", or when another skill hands off something to be spoken (a briefing, a summary, a finished-job notice).
---

# cj-tts

`speak` sends lines to `speakd`, a local daemon that keeps the models loaded and streams the audio to the speakers while it renders. `speak` returns at once; the audio plays in the background, so continue with the task while it talks. Lines queue behind whatever is already playing.

`speak`, `speakd` and the menu bar app (pause, mute, voice, speed, on-screen subtitles) live in the [cj-tts repo](https://github.com/damsleth/cj-tts). If `speak` is not on PATH or `speak --status` cannot reach the daemon, follow [references/setup.md](references/setup.md).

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
speak -i "..."        # interrupt whatever is playing, clear the queue, say this
speak -o out.wav -    # render to a file, never play
speak -l no "Hei, dette er en test."   # Norwegian (Phonon), whole call
speak -s "daily briefing" - < rows.txt # label shown with the subtitles
```

`speak` prints `playing on <device>`, the `saved …: afplay` line, or `not played: speech is disabled`; the output tells you which happened. Disabled means the user muted speech in the menu bar app: say so in your reply and leave it muted.

Voice, language, speed and volume are the user's settings. Pass `-v` or `-l` only when the content calls for it (a dialogue, a text in a known language), and give every multi-row script a short `-s` label so the subtitles show where the voice comes from.

Rows are `voice|tone|text`, or plain text that takes `-v`/`-t`. Voices `f` and `m`; tones `normal`, `thinking`, `happy`, `excited`, `serious`, `shout`. `-b 4` renders four takes per line and keeps the cleanest: about twice the time, for saved files only (live playback streams a single take). `-g` sets the exact silence between lines (default 0.4 s).

One call has one language and one voice family. Without `-l` the daemon follows the user's setting, which by default detects the language of the whole call; `-l en|no` fixes it. Norwegian lines go to Phonon, which ignores the tone. Run one `speak` per language.

## Writing for the ear

The voice is a person talking, so write what a person would say, then pick a tone per line.

- **One language per call.** Write the whole call in one language. In English, translate the content and replace names and terms in other languages with words the voice can pronounce ("Grandpa", "the rescue corps"): a Norwegian place name in an English row comes out mangled.
- **Norwegian**: the model expands dates ("17. desember"), amounts ("250 kr") and URLs itself, and the daemon spells out clock times and percentages. Write spaced thousands and small bare numbers as words ("to tusen fem hundre"). Pause hints and tones do not apply; use short sentences and `-g` for pauses.
- **One thought per row.** The daemon cuts a long row into sentences, so length is safe; a row is the unit that gets its own voice, tone and gap.
- **Numbers and codes**: in English the daemon spells out digits, clock times, dates and short capital-letter acronyms ("QRS 40213" is read letter by letter and digit by digit). Three acronyms in a row still trip the voice, so say what the thing is ("the rescue corps review") when the letters do not matter. A word the voice keeps saying wrong belongs in the user's vocabulary (the app's Vocabulary tab: written, say as, per language), not in a workaround in every script; suggest the term to the user.
- **Pauses**: `<p:200>`, `<p:500>`, `<p:900>` are short, medium and long hints, with lengths that vary per take; other values are read as text. Use `-g` for exact gaps between rows.
- **Texture**: hesitations ("um,", "I... I think so") and a change of tone between rows make it sound alive; laughs and breaths come from the model unprompted.
- **Two voices** suit a dialogue or a split by topic (one for work, the other for everything else).
- **Plain text only.** Markdown, URLs, file paths and code are read character by character; describe them instead.

Speech is for interactive sessions: a scheduled or unattended run stays silent unless the user asked for sound there.

Live playback starts within about a second of `speak` (a second more when the English model is cold, about four when Phonon is) and keeps ahead of the voice from there. A saved file waits for the whole script: rendering runs at about 0.65× real time on an M-series Pro, so a one-minute briefing takes about forty seconds.

## Spoken replies

`speak-reply` says the lead of an agent's final reply out loud: the first paragraph, at most three sentences, with code, tables, links, paths and emoji dropped. Stop hooks in Claude Code, Codex and omp run it. Replies from several sessions queue, each labelled with its harness and folder, and a session that repeats its last reply is spoken once. It does nothing unless `replies: on` is in `~/.config/cj-skills/cj-tts.md`, and skips turns that already spoke through VoiceMode `converse`. Hook setup: [references/replies.md](references/replies.md).
