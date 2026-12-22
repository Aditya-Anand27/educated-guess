# Educated Guess

A trainer for MBA case guesstimates, with cases set in India and Singapore. You solve a sizing question the way you would in an interview. Four agents set and check your number, your reasoning and your assumptions, and track whether you improve over weeks.

**Current state: mock mode.** All four agents run on rules and a hand-written bank. There are no AI calls and no cost. **The case figures and benchmarks were written from memory and are unverified**; live mode will check them against sources.

## Run
```bash
python3 server.py
```
Open http://localhost:8766. It uses only the Python standard library.

## The loop
1. **Today:** about 5 cases, from both markets and different industries.
2. **Solve:** write your reasoning in plain sentences, then give your answer and a 90% range. A timer runs (interviews allow about 5 minutes).
3. **Confirm:** the reviewer shows how it read your reasoning, as a driver tree (`name = value` lines). Correct it if it misread you.
4. **Review:** a verdict, your biggest mistake, one thing done well, logic findings, and your assumptions compared with benchmarks.
5. **Deck:** assumptions that were 1.5x or more off become reference cards. You recall them on a spaced schedule, and they come back as a warm-up before a later case that needs the same driver.
6. **Progress:** your typical miss, how often your 90% ranges hit, which logic errors you repeat, and which kind of assumption you get wrong.

## The agents
| Agent | File | What it does in mock mode | What it will do in live mode |
|---|---|---|---|
| Case setter | `agents/case_setter.py` | Picks 5 cases from `data/cases.json`. Every candidate goes through a quality gate, and rejections are logged (2 are planted to be rejected). Balances the two markets, avoids repeating an industry, and leans towards the assumption types you get wrong | Searches recent news, filings and statistics for new cases with a sourced answer, behind the same gate |
| Reasoning reviewer | `agents/reviewer.py` | Reads your sentences into a tree with rules. **Pass A** (before it sees the answer): stock vs. flow, time-period slips, a household share applied to people, double counting, replacement without growth, arithmetic, unstated assumptions, missing sanity check. **Pass B** (with the answer): compares each assumption with benchmarks and works out what fixing each one alone would do. Labels the outcome (solid / sound logic, wrong facts / flawed logic / right by accident) | Claude reads your reasoning and does the logic critique; the arithmetic and what-if checks stay in code |
| Case vetter | `agents/vetter.py` | Checks a topic you suggest: is there a determinable answer, and can it be reasoned to? (see below) | Searches for the published figure and its definition; Claude judges whether it can be reasoned to |
| Reference-deck researcher | `agents/researcher.py` | Turns wrong assumptions into cards from `data/benchmarks.json` | Researches each number with web search and drops any figure whose URL the search didn't return |

## Bring your own case
Type a topic on the Today page, e.g. *How many bird species are there in India?*, and the **case vetter** (`agents/vetter.py`) checks two things in order:
1. **Can the answer be determined?** Is there a published figure, with an exact definition and a source, to score you against? If the definition is ambiguous (as with "languages in India"), it offers a narrower question.
2. **Can you reason your way to a good guess?** Does the question break into everyday drivers (people × share × frequency, or population ÷ people served), or is it a count of a category you can only bound (species, islands, languages)?

The verdict is one of:
- **Good case:** added and scored.
- **Mostly recall:** added and scored, but labelled as a bounding exercise.
- **Logic review only:** no published answer, so it gets a reasoning review but no score.
- **Rejected:** not a number question, or nothing to score and nothing to reason through.

For recall topics it suggests better questions, about behaviour around the topic.

**Mock limits:** check 1 only knows the 7 stand-in topics in `data/known_answers.json` (unverified figures), and check 2 uses keyword rules. In live mode, Claude would do both, searching the web for the answer and its definition.

`engine.py` does all the maths in plain code: Indian and Singaporean number formats (lakh, crore, M, B, %), evaluating the tree, and the what-if checks.

## Measuring the reviewer
```bash
python3 eval_reviewer.py
```
This runs the reviewer on 9 answers with deliberately planted mistakes (`data/planted.json`) and reports what it caught, what it missed and any false alarms. It currently catches 8 of 8 with 0 false alarms. **That number is flattering:** I tuned the rules on these same 9 answers. A fair test needs new planted answers the rules haven't seen. The Progress page also counts how often you disagree with a finding.

## Running the case setter nightly
```bash
python3 -m agents.case_setter
```
This prepares the day's set. To run it automatically, add it to a scheduled job such as cron or launchd.

## Data
Everything is stored locally in `data/`: `educated_guess.db` (sets, attempts, cards, disputes), `traces.jsonl` (every agent step, shown under **Behind the scenes**) and `reviewer_eval.json`. Delete them to start over.
