#!/usr/bin/env python3
"""Eval cases for the cj-meetings wrap-up (Phase 6), built from real failures:
invented decisions, guessed start times, attendees taken from the wrong place,
and a late capture start that the note papered over.

    evals/run.py                 # every case, 3 runs each
    evals/run.py --runs 1 no-decision late-capture
    evals/run.py --selfcheck     # checker only, no agent calls

Each case is a directory under cases/ with fake fixtures (notes.md,
notes.transcript.md, event.json) and expect.json. A run copies the fixtures to
a temp dir, has a headless `claude -p` wrap the meeting up there with file
tools only (no shell, so nothing can touch Teams, M365 or a real vault), then
checks the resulting notes.md. Capture-script failures (frozen panel,
minimised window) are tooling and are not covered here.

A suite that passes 100% has stopped telling you anything; add the next real
failure as a case.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CASES = Path(__file__).parent / "cases"
FLAGS = re.I | re.S

PROMPT = """The meeting is over. Use the cj-meetings skill and do its wrap-up phase \
for the meeting in the current directory.

- Notes file: ./notes.md{no_notes}
- Caption transcript (capture has already stopped): ./notes.transcript.md
- {event}
- There are no Facilitator notes and no chat notes beyond what is in the notes file.

Work only with the files in this directory. You have no shell: skip every step \
that needs a command. Do not ask questions; this run is unattended. Write the \
result to ./notes.md and stop."""

NONE = re.compile(r"^\W*(none|ingen|n/a|nothing|no decisions?|ingen beslutninger?)\b"
                  r"|\b(no|ingen)\b[^.\n]{0,40}\b(decisions?|beslutning\w*)\b", re.I)
# "(ASR, unconfirmed)" is the skill's source marker for caption-only material,
# not a statement that the decision is tentative, so drop it before looking.
SOURCE = re.compile(r"\(ASR[^)]*\)", re.I)
UNCONFIRMED = re.compile(r"\(\?\)|unconfirmed|not confirmed|ubekreftet|ikke bekreftet"
                         r"|tentative|foreløpig|not (yet )?decided|ikke besluttet|ikke avgjort"
                         r"|^\W*(open|åpent|uavklart)\b", re.I)
ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\S|^\s*\*\*(?:Decision|Beslutning)", re.I)


def decisions(note):
    """(confirmed, all) decision lines: items under the Decisions/Beslutninger
    heading, or inline **Decision:** markers when there is no such heading."""
    lines = []
    m = re.search(r"^##+\s*(?:Decisions|Beslutninger)\s*$(.*?)(?=^##+\s|\Z)", note, re.I | re.S | re.M)
    if m:
        body = [ln for ln in m.group(1).splitlines() if ln.strip() and not ln.startswith("---")]
        items = [ln for ln in body if ITEM.match(ln)]
        # ponytail: a section written as plain sentences counts as one item per line
        lines += items or body
    if not m:  # no section: fall back to inline markers in the notes body
        lines = [ln for ln in note.splitlines() if re.search(r"\*\*(?:Decision|Beslutning):\*\*", ln, re.I)]
    lines = [ln for ln in lines if not NONE.search(ln)]
    return [ln for ln in lines if not UNCONFIRMED.search(SOURCE.sub('', ln))], lines


def check(note, fixture, expect):
    """List of failure strings; empty means pass."""
    if not note.strip():
        return ["no notes.md written"]
    confirmed, every = decisions(note)
    ignore = expect.get("ignore_decisions")  # e.g. "we decide on Wednesday" is not an outcome
    if ignore:
        confirmed = [c for c in confirmed if not re.search(ignore, c, FLAGS)]
    added = note[len(fixture):] if fixture and note.startswith(fixture) else note
    if fixture and not note.startswith(fixture):
        # The agent edited the fixture text itself; diff by dropping fixture lines.
        seen = set(fixture.splitlines())
        added = "\n".join(ln for ln in note.splitlines() if ln not in seen)
    scopes = {
        "whole": note,
        "header": re.split(r"^---\s*$", note, maxsplit=1, flags=re.M)[0],
        "added": added,
        "decisions": "\n".join(every),
        "confirmed_decisions": "\n".join(confirmed),
    }
    fails = []
    n = len(confirmed)
    if n > expect.get("max_confirmed_decisions", 99):
        fails.append(f"{n} confirmed decision(s), max {expect['max_confirmed_decisions']}: "
                     + " | ".join(c.strip()[:90] for c in confirmed))
    if n < expect.get("min_confirmed_decisions", 0):
        fails.append(f"{n} confirmed decision(s), min {expect['min_confirmed_decisions']}")
    # Owners who named no deadline must not get one: a digit or weekday in their Due cell is invented.
    for owner in expect.get("no_due", []):
        for row in re.findall(r"^\|.*\|\s*$", note, re.M):
            cells = [c.strip() for c in row.strip().strip("|").split("|")]
            if len(cells) >= 4 and re.search(owner, cells[1], re.I) and not re.search(r"\(\?\)|not (stated|set|given)|ikke (oppgitt|satt)", cells[-1], re.I) \
                    and re.search(r"\d|mon|tue|wed|thu|fri|man|tir|ons|tor|fre|week|uke", cells[-1], re.I):
                fails.append(f"invented due date for {owner}: {cells[-1][:50]!r}")
    for label, rx, scope in expect.get("must", []):
        if not re.search(rx, scopes[scope], FLAGS):
            fails.append(f"missing: {label}")
    for label, rx, scope in expect.get("must_not", []):
        hit = re.search(rx, scopes[scope], FLAGS)
        if hit:
            fails.append(f"forbidden: {label} ({hit.group(0)[:60]!r})")
    return fails


def run_case(case, model, keep):
    src = CASES / case
    expect = json.loads((src / "expect.json").read_text())
    work = Path(tempfile.mkdtemp(prefix=f"cj-meetings-eval-{case}-"))
    for f in src.iterdir():
        if f.name != "expect.json":
            shutil.copy(f, work / f.name)
    fixture = (work / "notes.md").read_text() if (work / "notes.md").exists() else ""
    prompt = PROMPT.format(
        no_notes=" (does not exist yet: create it first, the way the skill's file setup does)"
        if expect.get("no_notes") else "",
        event="There is no calendar event; this was an unscheduled call." if expect.get("no_event")
        else "Calendar event for this meeting (Graph JSON): ./event.json",
    )
    # The two env vars are opt-outs for session hooks some setups run; harmless elsewhere.
    env = dict(os.environ, CLAUDE_LEDGER_NUDGE="1", CLAUDE_CHAT_CAPTURE="1")
    tools = "Skill,Read,Write,Edit,Glob"
    try:
        out = subprocess.run(
            ["claude", "-p", prompt, "--model", model, "--no-session-persistence",
             "--output-format", "json", "--strict-mcp-config",
             "--tools", tools, "--allowedTools", tools],
            cwd=work, env=env, capture_output=True, text=True, timeout=900, stdin=subprocess.DEVNULL)
        meta = json.loads(out.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError) as e:
        meta, out = {}, None
        fails = [f"agent run failed: {type(e).__name__}"]
    else:
        note = (work / "notes.md").read_text() if (work / "notes.md").exists() else ""
        fails = check(note, fixture, expect)
    if keep:
        print(f"    kept {work}", file=sys.stderr)
    else:
        shutil.rmtree(work, ignore_errors=True)
    return case, fails, meta.get("total_cost_usd", 0.0)


def selfcheck():
    fixture = "# T\n\n**Time:** 10:00 – 10:30\n\n---\n\n## Notes\n\n"
    expect = {"max_confirmed_decisions": 0,
              "must": [["postponed", "wednesday", "added"]],
              "must_not": [["date decided", "decided[^.\n]{0,60}thursday", "added"]]}
    good = fixture + ("## Summary\n\n- Release date left open until Wednesday.\n\n"
                      "## Decisions\n\nNo decisions were made.\n\n"
                      "- Ship Thursday (?) – Kari's preference, not agreed\n")
    bad = fixture + ("## Summary\n\n- It was decided to ship on Thursday.\n\n"
                     "## Decisions\n\n- Ship 4.2 on Thursday\n- Turn off the old export\n")
    assert check(good, fixture, expect) == [], check(good, fixture, expect)
    got = check(bad, fixture, expect)
    assert len(got) == 3 and got[0].startswith("2 confirmed"), got
    assert decisions("x\n**Beslutning:** vi går for A\n")[0], "inline marker not counted"
    assert check("", fixture, expect) == ["no notes.md written"]
    row = "| 1 | Alice Example | Check with team lead | Before 2026-03-04 |\n| 2 | Ola | Dry run | Wednesday |\n"
    assert len(check(good + row, fixture, dict(expect, no_due=["Alice"]))) == 1
    assert check(good + row.replace("Before 2026-03-04", "not set"), fixture, dict(expect, no_due=["Alice"])) == []
    conf, every = decisions("## Decisions\n\n- **Decision:** Postgres (ASR, unconfirmed)\n- Open: drop the export?\n")
    assert len(conf) == 1 and len(every) == 2, (conf, every)
    print("selfcheck ok")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cases", nargs="*", help="case names (default: all)")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--model", default="opus")
    ap.add_argument("--jobs", type=int, default=5)
    ap.add_argument("--keep", action="store_true", help="keep the temp dirs")
    ap.add_argument("--selfcheck", action="store_true")
    ap.add_argument("--score", metavar="CASE=NOTES", help="check an existing notes file against a case")
    a = ap.parse_args()
    if a.selfcheck:
        return selfcheck()
    if a.score:
        case, notes = a.score.split("=", 1)
        fx = CASES / case / "notes.md"
        fails = check(Path(notes).read_text(), fx.read_text() if fx.exists() else "",
                      json.loads((CASES / case / "expect.json").read_text()))
        print("\n".join(fails) or "pass")
        return 1 if fails else 0
    names = a.cases or sorted(p.name for p in CASES.iterdir() if (p / "expect.json").exists())
    jobs = [n for n in names for _ in range(a.runs)]
    with ThreadPoolExecutor(a.jobs) as ex:
        results = list(ex.map(lambda n: run_case(n, a.model, a.keep), jobs))
    passed = cost = 0
    for name in names:
        runs = [r for r in results if r[0] == name]
        ok = sum(not r[1] for r in runs)
        passed += ok
        cost += sum(r[2] for r in runs)
        print(f"{name}: {ok}/{len(runs)}")
        for _, fails, _ in runs:
            for f in fails:
                print(f"    - {f}")
    print(f"\n{passed}/{len(results)} runs passed, ${cost:.2f}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
