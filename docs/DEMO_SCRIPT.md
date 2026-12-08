# Demo script: ten scenes, about 4 minutes 40 seconds

Every result below was checked on 7 December 2026 against the demo workspace, using a
scratch database. If a screen shows something different, say what it shows: do not read
the expected line.

## Before recording

```bash
.venv/bin/python -m memorymesh.api     # API + UI on http://127.0.0.1:8000
```

- Have two terminal tabs open in the project folder and the browser at
  http://127.0.0.1:8000, showing the badge **Your data**.
- Use a scratch database if you do not want the Add scene in your real memory:
  `MEMORYMESH_DB_URL=sqlite:////tmp/mm-demo.db .venv/bin/python -m memorymesh.api`.
  (The Add scene runs in the demo workspace anyway, so real data is not touched.)
- Keep this text ready to paste for scene 8:
  `Server B no longer runs Python 3.11. Maybe Bob works in Sales. Bob is settled in Pune now.`

## Scenes

| # | Time | Scene |
|---:|---|---|
| 1 | 0:00–0:20 | The problem |
| 2 | 0:20–0:50 | The demo report in the terminal |
| 3 | 0:50–1:10 | Load the demo in its own workspace |
| 4 | 1:10–1:35 | One claim's provenance and history |
| 5 | 1:35–2:15 | The time slider: true then, believed then |
| 6 | 2:15–2:35 | Abstention |
| 7 | 2:35–3:00 | Resolve a contradiction |
| 8 | 3:00–3:40 | Negation, a hedge, and a sentence it cannot read |
| 9 | 3:40–4:20 | The honest numbers |
| 10 | 4:20–4:40 | Exit demo, and what is next |

### 1. The problem (0:00–0:20)

**Show:** the top of `README.md`.

**Say:** "Agent memory is usually a pile of text. When two memories disagree, the agent
gets both and guesses. MemoryMesh decides what to do with each statement when it arrives.
It keeps the old value with a validity window and records why, using 14 named rules
rather than a model."

### 2. The demo report (0:20–0:50)

**Do:** `.venv/bin/python -m memorymesh.demo`, then scroll to the end.

**Show:** the `=> SUPERSEDE (supersede_or_retroactive)` line, the `=> RETROACTIVE_INSERT`
line, the two `=> REJECT` lines, and **"33 of 33 checks passed"**.

**Say:** "Sixteen statements from different sources. Server A moves from Python 3.10 to
3.12. A log that arrives late says it briefly ran 3.11 in April, and that is inserted
into the past. A rumour is rejected. Each line names the rule that fired."

### 3. Load the demo in its own workspace (0:50–1:10)

**Do:** point at the badge **Your data**, then press **Load demo scenario**.

**Show:** the badge changes to **Demo data (in memory)**, and the graph fills.

**Say:** "The demo runs in a separate in-memory workspace with its clock fixed at
1 September 2025. My real data and the real clock are never touched. In the first submitted
version, this button wiped the real database."

### 4. One claim's provenance and history (1:10–1:35)

**Do:** click Server A's **3.10** claim in the graph (or open it from Server A's details).

**Show:** the sources and quotes, the decision history (ADD, then SUPERSEDE, then the
retroactive split), and the revisions.

**Say:** "Nothing is deleted. 3.10 is closed, not removed, and every change to it has a
decision-log row and a revision. That is what lets the system answer what it believed in
the past."

### 5. The time slider (1:35–2:15)

**Do:** on the **Ask** tab, ask `What Python version does Server A use?`. The answer is
**3.12**. Drag the time slider:

| Slider | Expected answer |
|---|---|
| 6 March 2025 | 3.10 |
| 15 April 2025 | 3.11 (the late log) |
| 1 May 2025 | 3.10 (resumed) |
| 1 May 2025, tick **only what was known then** | 3.10, shown as *active* |

**Say:** "The first three answer what was true then. The last answers what the system
believed on 1 May. The April log had not arrived yet, so 3.10 was still current."

### 6. Abstention (2:15–2:35)

**Do:** ask `What is Server A's favourite opera?`, then `Who won the World Cup?`.

**Show:** no answer, each with a reason:
- "No memory of Server A prefers in scope {'use': 'opera'}."
- "Nothing in memory is relevant to 'won world cup' (best relevance 0.20, below the floor
  of 0.65)."

**Say:** "The first submitted version answered both with Server A's library and Python version.
Now it keeps every constraint of the question and says when memory has no answer."

### 7. Resolve a contradiction (2:35–3:00)

**Do:** open **Conflicts**. Alice's office is **Berlin** (HR) against **Munich** (office
directory), for the same date. Press **Keep A**, then open **Decisions**.

**Show:** the RESOLVE row at the top, and the conflict closed.

**Say:** "Two credible sources disagree about the same period, so the system does not
pick one. Both stay contested, with lower confidence, until a person decides. The
decision is logged like everything else."

### 8. Negation, a hedge, and a sentence it cannot read (3:00–3:40)

**Do:** on **Add**, paste the prepared text (source `me`, user statement) and press
**Add to memory**:

`Server B no longer runs Python 3.11. Maybe Bob works in Sales. Bob is settled in Pune now.`

**Show:** three cards, one per sentence:

| Sentence | Outcome |
|---|---|
| Server B no longer runs Python 3.11. | **ended**: closes the 3.11 claim; nothing new stored |
| Maybe Bob works in Sales. | **disputed**: a hedge does not replace the firmer Engineering/Platform claim |
| Bob is settled in Pune now. | **unparsed**: no known pattern; kept for retry |

**Do:** in the third card, edit the text to `Bob moved to Pune.` and press **Retry**. It
becomes **accepted**.

**Say:** "A negation is never stored as a fact. A hedge can dispute a claim but not
replace it. When the extractor does not understand a sentence, it says so, keeps the
text and lets me retry. Nothing is lost silently, and nothing false is guessed."

### 9. The honest numbers (3:40–4:20)

**Do:** in a terminal, run `.venv/bin/python -m eval.run | head -5`, then open
`eval/heldout_v2_results.md` at the score table.

**Show:** core 59/60, paraphrase 15/26. Then held-out v2: **9/30**, with 0 false claims
and 0 wrong answers.

**Say:** "I wrote the core labels myself, so 59 out of 60 only shows the rules do what
they are documented to do. The real test is two held-out sets that I wrote and ran once
each: 7 out of 30, then 9 out of 30. That is low, and most misses are wording the
extractor has no pattern for. But in v2 every miss was a visible 'not understood', not a
wrong fact. The two sets have different items, so this is not a controlled comparison.
Fixes I made after reading a set are labelled post-hoc and were not re-scored."

### 10. Exit demo, and what is next (4:20–4:40)

**Do:** press **Exit demo**.

**Show:** the badge returns to **Your data**, with your own memory unchanged.

**Say:** "The engine is deterministic, bitemporal and auditable. The weak part is reading
ordinary language with patterns. The next step is to measure the LLM extractor on a
held-out set written by someone else. It is built behind an interface but has never been
run."

## If time is short

Drop scene 4 (25 s) and shorten scene 2 to the final line. Do not drop scene 9.

## Optional extra (not in the five minutes)

`.venv/bin/python -m memorymesh.agent --demo` shows an agent asking the same question as
memory learns: nothing, then 3.10, then 3.12, then 3.12 with the rumour rejected.
