---
name: grill-me
description: A structured interview that closes the open decisions of a Database Modernisation plan, in rounds of 4 questions, and records each answer in TARGET.yml, a decision record, a review log, a glossary and an interview log, with a git checkpoint for each round so that a round or a session can be rolled back. Use "grill me on T-RAW-4", "grill me on phase 2", "grill me on all blockers" or "grill me on the parked ones".
disable-model-invocation: true
---

# Grill me: close the open decisions of a plan

For: the people who decide the target, for example a data engineer, a platform owner or a data owner. The agent is the interviewer.

Based on the "grilling" and "grill-with-docs" skills by Matt Pocock (github.com/mattpocock/skills), adapted to the plan of this plugin. The rounds of 4 and the "discuss later" verdict follow the rule review of the code modernization plugin.

The session closes decisions. It does not build anything. Do not start BUILD, and do not change code, databases or documents.

To let agents answer instead of a person, with one pull request review at the end, use the `debate` skill. It uses the same frontier, review log and checkpoints.

## The rules

- **Facts are your job.** Never ask a person for a fact that you can find. Look in the artefacts (`scripts/explain.py`), the evidence, the source documents and the repositories first. Use a sub-agent for a long search.
- **Decisions are the person's.** Put each decision to the person, and wait for the answer. Do not record a decision that the person did not make.
- **Recommend.** Give a recommended answer for each question, with the source or the claim that supports it, for example `[P2#batch-design]` or `(F-stale-raw-layer)`. If no source supports a recommendation, say "No recommendation: the sources do not say."
- **"Not sure" is a good answer.** Park the question for a session with other people. Do not push for an answer.
- **Nothing silently assumed.** If an answer depends on another open decision, say so, and ask that decision first.
- Write in ASD-STE100: short sentences, active voice, no contractions.

## Scope

The person names the scope. Map it to the frontier script:

| The person says | Scope |
|---|---|
| "grill me", "grill me on the next decisions" | (none): the lowest phase with a blocked item |
| "grill me on T-RAW-4", "on T-RAW-4 and T-RAW-6" | `--item T-RAW-4,T-RAW-6` |
| "grill me on phase 2" | `--phase 2` |
| "grill me on all blockers", "on everything open" | `--all` |
| "grill me on the parked ones", "on the discuss list" | `--discuss` |
| "grill me on the answers to confirm", for the accountable people | `--confirm` |
| "record the answers from the report", with an answers file | see "Answers from the report" |

## Before the first round

1. Find the run: the folder with `.modernise/analysis/<system>/data/plan.json`. The scripts are in `scripts/` of this plugin. Resolve the plugin root `<plugin>` by ascending two levels (parent.parent) from the actual directory of this loaded `SKILL.md` file. The environment variable `${CLAUDE_PLUGIN_ROOT}` is optional and is not guaranteed in terminal executions or Markdown interpolation. Never resolve `<plugin>` from the shell working directory, and do not confuse it with `--workspace`. Always use quoted absolute script paths for `<plugin>/scripts/...`.
2. Get the frontier:

   ```bash
   python "<plugin>/scripts/frontier.py" <system> --workspace "<workspace>" <scope>
   ```

   It gives one entry for each question, in rounds of 4, and lists the parked items.
3. Tell the person the scope in one sentence, for example "Phase 1 (Foundations): 4 decisions and 8 proposals, in 3 rounds."
4. For each `fact` entry, find the fact yourself. If you find it, record it with the verdict `fact` (see "After each round"). If you cannot find it, say what you tried and who can find it.
5. Look for an open session: `python "<plugin>/scripts/grill_session.py" status <system> --workspace "<workspace>"`. If one is open for the same scope, ask the person: "Continue S-<NNN>, or start a new session?" To continue, keep its ID and its checkpoint, and go to "Each round".
6. Start the session. This commits the current state as the checkpoint, and starts the interview log:

   ```bash
   python "<plugin>/scripts/grill_session.py" start <system> --workspace "<workspace>" --scope "<scope>" --interviewee "<name or role>" --can-decide "<item IDs>"
   ```

   Add `--new` only if the person wants a new session while one is open. The workspace must be a git repository. If it is not, ask the person before you run `git init` in it.
7. Ask the person which decisions they can make. Each open question in the source documents names who is accountable (the RACI). If the person is not accountable, their answers are proposals for the accountable person to confirm.

## Answers from the report

A person can answer the open questions in the HTML report ("Plan in full", or "Answer" on a card of the board) and download an answers file. The file is a proposal from outside: check it before you use it.

1. Start or continue a session as in "Before the first round" (steps 5 to 7). The `--can-decide` of the session says which answers are decisions.
2. Check the file and make the entries:

   ```bash
   python "<plugin>/scripts/grill_session.py" answers <system> --workspace "<workspace>" --file "<answers.json>" --out "<entries.json>" --session S-<NNN>
   ```

   On an error it writes nothing. Tell the person each error. A question that changed after the answer must be answered again on the current report.
3. Show the person the entries in one table (item, answer, verdict), and ask them to confirm before you record. Do not change an answer.
4. Record each entry as in "After each round" (`TARGET.yml`, the decision record, the review log), then run `round` with the entries file.

## Each round

Ask up to 4 questions in one round, using the structured question tool available in the current client:
- In VS Code: use `vscode_askQuestions`.
- In Copilot CLI: use `ask_user` if available.
- In Claude Code: use `AskUserQuestion`.

If no suitable question tool is available in the environment, stop explicitly and explain the limitation. Do not silently fall back to chat questions, and do not make up answers.

Take the questions of the next round number from the frontier. If the client tool limits the number of questions per call, split the round into separate compliant tool calls while keeping the question order.

For each question:

- **header:** the item ID, for example `T-RAW-4`.
- **question:** one sentence that asks the decision. Add the recommendation and its source in one more sentence. For example: "Which raw tables are in scope? The source page lists 10, and the pipeline proposal checks 8 [P3#1-summary, P2#acceptance-checks-for-each-batch]."
- **options**, always 4:
  1. The recommended answer, with "(Recommended)" at the end of the label.
  2. One other answer that the sources give, for example the other side of a conflict.
  3. "Not sure: discuss later". Its description says: "Park this question for a session with other people."
  4. "Let's talk about this first". Its description says: "Stop for a side discussion now, then come back to this question."

  Do not assume that the client tool automatically appends an "Other" option. Allow free-text answers (for example, keep freeform text enabled or provide an explicit free-choice option when required by the tool). Keep the person's exact words.
- For a group of proposals in the same area, you can ask one question, for example "Do you agree to T-ACC-1 and T-ACC-2 as written?". Use the options "Agree as written (Recommended)", "Agree with changes", "Not sure: discuss later" and "Let's talk about this first".

Then wait for the answers. Record this round before you ask the next one.

## Pause and side discussion

The person can stop the interview at any time. Never record an answer that the person did not give.

- **"Let's talk about this first"**, a "Skip", or a closed question: stop the round. Record each question without an answer with the verdict `skip`. A skip is not an answer: do not change `TARGET.yml` for it. Record the questions that have an answer as usual.
- **A skipped question comes back.** The next session asks it first in its phase, and says when it was skipped. A `discuss` item does not come back until the person asks for the parked ones.
- **The side discussion:** answer the person's questions freely. You can look up facts, read the sources and show evidence. Do not change `TARGET.yml` during the discussion.
- **After the discussion,** write 2 or 3 sentences in the log. Say what the discussion found, and if the recommendation changed:

  ```bash
  python "<plugin>/scripts/grill_session.py" note <system> --workspace "<workspace>" --session S-<NNN> --item <T-…> --text "<summary>"
  ```
- **Restart:** when the person says "back to the grill", "continue" or similar, get the frontier again with the same scope, and ask the open questions again. Use the new recommendation if the discussion changed it.
- **Another day:** the session stays open. The next `grill-me` finds it with `status` (see "Before the first round"), and its checkpoint stays the same.

## After each round

1. **The review log.** Record every answer, also the parked ones:

   ```bash
   python "<plugin>/scripts/decision_reviews.py" add <system> --workspace "<workspace>" --item T-RAW-4 --verdict <decided|proposed|discuss|fact|skip> --question "<question>" --recommended "<recommendation>" --answer "<answer>" --by "<name or role>" --decides "<accountable role>" --record "<decision file>" --note "<what to clear up, for discuss>"
   ```

   For `discuss`, write in `--note` what the session must clear up, and who must be there. The script writes `DECISION_REVIEWS.json` and `DECISION_REVIEWS.md`. The Markdown file starts with the parked questions, so that it is the agenda for the session.
2. **`TARGET.yml`**, for each answer that is not parked:
   - `decided`: set `status: decided`, and set `record:` to the decision record file. Change `target:` if the answer changed it. Remove `conflict:` if the answer settles it.
   - `proposed`: keep `status: proposed`. Change `target:` to the answer, and add `note: "Proposed by <role> on <date>. To confirm by <accountable role>."`
     Set `confirm_by: "<accountable role>"` too. The open-questions board groups the cards by this field.
   - `fact`: add the fact to `note:`, with its source.
3. **A decision record** for each `decided` or `proposed` answer, in `.modernise/analysis/<system>/decisions/D-<NNN>-<slug>.md`:

   ```markdown
   # D-<NNN>: <decision in one sentence>

   For: the people who build and review the change.

   | Item | Value |
   |---|---|
   | Date | <date> |
   | Decided by | <name or role>. Status: decided, or proposed to <role> |
   | Plan items | <T-…> |
   | Sources | <P…, Q…, F-…> |

   ## Context
   <two or three sentences: the question and the facts>

   ## Decision
   <the answer>

   ## Consequences
   <what it unblocks, what it changes, what it costs>
   ```
4. **The glossary**, `.modernise/analysis/<system>/GLOSSARY.md`. Add each new term that the round used, with a one-sentence definition. Do not repeat a term.
5. Run PLAN and the renderers again, and tell the person what the round unblocked:

   ```bash
   python "<plugin>/scripts/build_plan.py" <system> --workspace "<workspace>"
   python "<plugin>/scripts/render_plan.py" <system> --workspace "<workspace>"
   python "<plugin>/scripts/render_report.py" <system> --workspace "<workspace>"
   python "<plugin>/scripts/render_topology_html.py" <system> --workspace "<workspace>"
   python "<plugin>/scripts/render_html.py" <system> --workspace "<workspace>"
   ```

   If `build_plan.py` reports a validation error, fix `TARGET.yml` first.
6. Record the round in the interview log. This commits every change of the round, so that the round can be rolled back. Write the entries of the round to a JSON file outside the run folder first: a list of objects with `item`, `question`, `recommended`, `answer`, `verdict`, and `record` or `note` where they apply.

   ```bash
   python "<plugin>/scripts/grill_session.py" round <system> --workspace "<workspace>" --session S-<NNN> --entries <file.json>
   ```

7. Get the frontier again with the same scope. A parked item does not come back, except with `--discuss`. Then ask the next round.

## Roll back

If the person wants to undo answers, use the checkpoints. Never use `git reset` or delete a commit.

1. Show what would change. Without `--yes`, the command changes nothing:

   ```bash
   python "<plugin>/scripts/grill_session.py" rollback <system> --workspace "<workspace>" --session S-<NNN> --round <N> --reason "<why>"
   ```

   `--round N` undoes round N and the rounds after it. `--all` undoes the whole session.
2. Tell the person which files go back, and ask them to confirm.
3. Run the same command with `--yes`. It restores the files, keeps the interview log, marks the rounds as rolled back, and commits that as a new commit. Every earlier state stays in git.
4. Run PLAN and the renderers again. Then get the frontier, because the questions of those rounds are open again.

To undo only one answer of a round, change that item in `TARGET.yml` and the review log by hand, and record it as a new round with the verdict that the person gives now.

To see the sessions: `python "<plugin>/scripts/grill_session.py" log <system> --workspace "<workspace>"`.

## End of the session

The session ends when the frontier of the scope is empty, or when the person stops. Then:

1. List the decisions made, the proposals sent for confirmation, the parked questions and the facts still to find, with who acts on each.
2. Point to `DECISION_REVIEWS.md` as the agenda for the parked questions, and to the interview log in `interviews/`.
3. Close the session: `grill_session.py end <system> --workspace "<workspace>" --session S-<NNN> --summary "<one sentence>"`.
4. Ask the person to confirm that you both understand the result in the same way. Do not act on the result before they confirm.
5. If the source documents must change, for example the status of an open question, list the changes. Make them only if the person asks.
