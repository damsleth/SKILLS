# Spoken replies

`speak-reply` says the lead of an agent's final reply out loud through `speak`. It drops code blocks, tables, headings, links, paths, inline code and emoji and keeps the first paragraph (3 sentences, 400 characters at most). It detaches `speak`, so a hook returns at once.

The daemon picks the voice from the language of the whole reply, queues the reply behind whatever is playing, and labels it with its source (`claude · myrepo`: the harness from the payload's transcript path, the folder from its `cwd`). A reply identical to the same source's last one is skipped, and a newer reply replaces an older one from the same source that is still waiting.

It does nothing unless `~/.config/cj-skills/cj-tts.md` has this line (off when missing):

```
replies: on
```

It also stays quiet when the turn already spoke through the VoiceMode MCP `converse` tool, and inside an `agent-bridge` call.

```bash
speak-reply <<< "Hello there. This is a test."   # installed by the cj-tts repo's `make install`
```

Input is plain markdown on stdin, or a Stop-hook JSON payload (`last_assistant_message`, `transcript_path`, `cwd`). A plain-text caller names itself with `speak-reply --source "omp · myrepo"`.

## Claude Code

Add to `~/.claude/settings.json`, under `hooks.Stop`. Keep it synchronous: `claude -p` cancels async hooks on exit, and the script returns in well under a second.

```json
{"type": "command", "command": "\"$HOME/.local/bin/speak-reply\"", "timeout": 5}
```

## Codex CLI

Add the same entry to `~/.codex/hooks.json` under `Stop`. Codex does not run a hook until you trust it: open `/hooks` in the Codex TUI and approve the new Stop hook. Without that the hook is skipped silently.

## omp (oh-my-pi)

Put an extension in `~/.omp/agent/extensions/` that listens to `session_stop`. It fires for the main session only (never for subagents), carries `last_assistant_message` and the turn's messages, and the extension pipes the text into `speak-reply`:

```ts
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { spawnSync } from "node:child_process";
import { homedir } from "node:os";
import { basename, join } from "node:path";

export default function speakReply(pi: ExtensionAPI) {
	pi.on("session_stop", event => {
		const last = event.last_assistant_message;
		const text = Array.isArray(last?.content) ? last.content.map((b: any) => (b.type === "text" ? b.text : "")).join("") : "";
		if (!text.trim()) return;
		for (const m of [...event.messages].reverse()) { // skip a turn that already used VoiceMode `converse`
			if (m.role === "user") break;
			const names = Array.isArray(m.content) ? m.content.map((b: any) => (b.type === "toolCall" ? b.name.toLowerCase() : "")) : [];
			if (names.some((n: string) => n.includes("voicemode") && n.includes("converse"))) return;
		}
		const source = `omp · ${basename(process.cwd())}`;
		spawnSync(join(homedir(), ".local/bin/speak-reply"), ["--source", source], { input: text, stdio: ["pipe", "ignore", "ignore"], timeout: 3000 });
	});
}
```

## Limits

- The voice follows `speak`'s `autoplay:` setting; with `headphones` and speakers active the line is saved to a file instead of played.
- Language detection counts common Norwegian and English words over the whole reply. A short reply with none of them falls back to English, and a Norwegian reply read by the English voice comes out as gibberish; set the language in the menu bar app when that keeps happening.
- Every session with the hook speaks. Mute from the menu bar app, or set `replies: off`.
