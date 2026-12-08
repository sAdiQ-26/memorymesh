# Submission checklist

**Deadline: 8 December 2026, 11:59 PM IST.**

## Submit these

- [ ] **GitHub repo link:** https://github.com/sAdiQ-26/memorymesh (branch `main`, latest
  commit after the cleanup)
- [ ] **Presentation:** [`docs/MemoryMesh_Presentation.pptx`](MemoryMesh_Presentation.pptx)
  and [`docs/MemoryMesh_Presentation.pdf`](MemoryMesh_Presentation.pdf)
- [ ] **Demo video link:** Google Drive, sharing set to "Anyone with the link can view"
- [x] **README intro written by me:** done, it replaced `<!-- SADIQ INTRO -->` in the
  cleanup commit

Check the hackathon's submission form for any extra fields; this list is based on what I
know.

## Tonight, in IST

| Time | Task |
|---|---|
| 6:00–7:00 PM | Claude Code runs the cleanup (repo, deck, checklist); I review and push |
| 7:00–7:30 PM | README intro (already in the cleanup commit: just read the README once) |
| 7:30–8:00 PM | Check the deck and the PDF; fix wording if needed (docs only) |
| 8:00–8:30 PM | Video dry run, once, with this plan |
| 8:30–9:30 PM | Record the video (one or more takes) |
| 9:30–10:00 PM | Upload to Google Drive, set "Anyone with the link can view", copy the link |
| 10:00–10:30 PM | Final check: open the repo, deck and Drive link in a private window; submit |
| 10:30–11:59 PM | Buffer for problems |

## Video plan: about 5 minutes

Based on [`DEMO_SCRIPT.md`](DEMO_SCRIPT.md), which has the full lines and expected
results.

**Before recording**

- Start the API: `.venv/bin/python -m memorymesh.api` (UI at http://127.0.0.1:8000).
- Two terminal tabs in the project folder. The browser shows the badge **Your data**.
- Optional scratch database:
  `MEMORYMESH_DB_URL=sqlite:////tmp/mm-demo.db .venv/bin/python -m memorymesh.api`
- Text ready to paste for scene 8:
  `Server B no longer runs Python 3.11. Maybe Bob works in Sales. Bob is settled in Pune now.`
- Short on time? Drop scene 4 and shorten scene 2 to its last line. **Never drop
  scene 9.**

**1. The problem** (0:00–0:20)
- Show: the top of `README.md`.
- Say: "When two memories disagree, most agents get both and guess. MemoryMesh decides
  what to do with each statement when it arrives, keeps the old value, and records why."

**2. The demo report** (0:20–0:50)
- Do: `.venv/bin/python -m memorymesh.demo`, scroll to the end.
- Show: the SUPERSEDE line, the RETROACTIVE_INSERT line, the two REJECT lines,
  "33 of 33 checks passed".
- Say: "Sixteen statements from different sources, and each line names the rule that
  fired. A late log is inserted into the past, and a rumour is rejected."

**3. Load the demo** (0:50–1:10)
- Do: point at **Your data**, press **Load demo scenario**.
- Show: the badge becomes **Demo data (in memory)**; the graph fills.
- Say: "The demo runs in its own in-memory workspace, with its clock fixed at
  1 September 2025. My real data is never touched."

**4. One claim's history** (1:10–1:35)
- Do: click Server A's **3.10** claim.
- Show: sources, the decision history (ADD, SUPERSEDE, the retroactive split), revisions.
- Say: "Nothing is deleted. 3.10 is closed, and every change has a decision-log row and a
  revision."

**5. The time slider** (1:35–2:15)
- Do: on **Ask**, ask `What Python version does Server A use?` (answer **3.12**), then
  drag the slider:
  - 6 March 2025 → 3.10
  - 15 April 2025 → 3.11
  - 1 May 2025 → 3.10
  - 1 May 2025 with **only what was known then** ticked → 3.10, shown as active
- Say: "The first three answer what was true then. The last answers what the system
  believed on 1 May, before the April log arrived."

**6. Abstention** (2:15–2:35)
- Do: ask `What is Server A's favourite opera?`, then `Who won the World Cup?`.
- Show: no answer, each with a reason.
- Say: "It keeps every constraint of the question, and says so when memory has no
  answer."

**7. Resolve a contradiction** (2:35–3:00)
- Do: **Conflicts** → Alice's office, Berlin (HR) against Munich (office directory) →
  **Keep A** → **Decisions**.
- Show: the RESOLVE row at the top.
- Say: "Two credible sources disagree about the same period, so both stay contested
  until a person decides. The decision is logged."

**8. Negation, a hedge, a sentence it cannot read** (3:00–3:40)
- Do: on **Add**, paste the scene 8 text (source `me`, user statement), press **Add to
  memory**.
- Show: **ended**, **disputed**, **unparsed**. Edit the third card to
  `Bob moved to Pune.` and press **Retry**: it becomes **accepted**.
- Say: "A negation closes a claim, a hedge can only dispute one, and a sentence it cannot
  read is kept for retry. Nothing is lost silently, and nothing false is guessed."

**9. The honest numbers** (3:40–4:20)
- Do: `.venv/bin/python -m eval.run | head -5`, then open `eval/heldout_v2_results.md` at
  its "Score" section.
- Show: core 59/60, paraphrase 15/26. Held-out v2: **9/30**, with 0 false claims and 0
  wrong answers.
- Say: "I wrote the core labels, so 59 of 60 only shows the rules do what they say. The
  held-out sets, run once, gave 7 of 30 and then 9 of 30: low, but in v2 every miss was a
  visible 'not understood', not a wrong fact."

**10. Exit demo** (4:20–4:40)
- Do: press **Exit demo**.
- Show: the badge is back to **Your data**.
- Say: "The engine is deterministic, bitemporal and auditable; the weak part is reading
  ordinary language. Next: measure the LLM extractor on a held-out set written by
  someone else."

**Recording tips**

- Turn on Do Not Disturb; close notifications.
- Record one take per scene if the tool allows.
- Check the audio with a short test first.
- Keep it under 5 minutes.

## Before you submit

- [ ] `.venv/bin/python -m pytest -q` → 812 passed
- [ ] `.venv/bin/python -m memorymesh.demo` → 33 of 33 checks
- [ ] No broken links in the README
- [ ] The AI-assistance disclosure ("How I built this" in the README) is present and
  honest
