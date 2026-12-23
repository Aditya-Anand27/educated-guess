# Educated Guess

A trainer for MBA case guesstimates, with cases set in India and Singapore. You solve a sizing question the way you would in an interview. Four agents set and check your number, your reasoning and your assumptions, and track whether you improve over weeks.

**Two modes.**
- **Mock mode** needs nothing but Python. All four agents run on rules and a hand-written bank, at no cost.
- **Live mode** uses Claude (`claude-opus-5-5`) in all four agents: reviewing your reasoning, vetting your topics, finding fresh cases and checking benchmark figures. The maths and scoring always stay in code.

**The bank's case figures and benchmarks were written from memory and are unverified.** In live mode they're replaced by sourced figures as the agents check them: a benchmark is marked "✓ sourced" once checked, and fresh cases and vetted topics come with their source.

## Run
**Mock mode:** no install needed.
```bash
python3 server.py --mock
```

**Live mode:** uses your own Anthropic credentials.
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```
```bash
ant auth login        # or: export ANTHROPIC_API_KEY=...
```
```bash
.venv/bin/python server.py
```
Open http://localhost:8766. At startup the server checks your credentials with a free call. If anything is missing (the package, a sign-in or a key, or the network), it starts in mock mode and prints the reason.

### Keys and cost
- **The app never reads, stores or logs your key.** The Anthropic SDK finds your credentials itself, from `ANTHROPIC_API_KEY` or an `ant auth login` sign-in. Never put a key in this repo: `.env` is git-ignored, but an environment variable is safer still.
- **Set a spending cap:** prepaid credit with auto-reload off, or a spend limit on a workspace you create for this app.
- **Each Claude call is logged** with its tokens, searches, estimated cost and time in `data/traces.jsonl` (the page's **Behind the scenes** drawer shows what the agents did, not what it cost).

Rough costs per action, measured:

| Action | Claude calls | Cost |
|---|---|---|
| Reviewing a solved case | 2 | ~$0.02 |
| Vetting a topic with web search | 2 | ~$0.25 |
| The planted-mistakes test | 18 | ~$0.25 |
| Finding 2 fresh cases | 2 | ~$0.40 |
| Checking benchmarks before they become cards (only when you're 1.5x+ off on an unchecked one) | 2 | ~$0.10 each |

$5 of credit covers a lot of practice.

## The loop
1. **Today:** about 5 cases, from both markets and different industries.
2. **Solve:** write your reasoning in plain sentences, then give your answer and a 90% range. A timer runs (interviews allow about 5 minutes).
3. **Confirm:** the reviewer shows how it read your reasoning, as a driver tree (`name = value` lines). Correct it if it misread you.
4. **Review:** a verdict, your biggest mistake, one thing done well, logic findings, and your assumptions compared with benchmarks.
5. **Deck:** assumptions that were 1.5x or more off become reference cards. You recall them on a spaced schedule, and they come back as a warm-up before a later case that needs the same driver.
6. **Progress:** your typical miss, how often your 90% ranges hit, which logic errors you repeat, and which kind of assumption you get wrong.

## The agents
| Agent | File | Mock mode | Live mode |
|---|---|---|---|
| Case setter | `agents/case_setter.py` | Picks 5 cases from `data/cases.json`. Every candidate goes through a quality gate, and rejections are logged (2 are planted to be rejected). Balances the two markets, avoids repeating an industry, and leans towards the assumption types you get wrong | **Live.** "Find 2 fresh cases" (or the nightly job): Claude searches recent statistics and filings for figures that make good guesstimates and writes the cases. The code keeps a case only if it passes the same gate, has a source page the search actually returned, has at least two benchmark drivers, and balances the markets |
| Reasoning reviewer | `agents/reviewer.py` | Reads your sentences into a tree with rules. **Pass A** (before it sees the answer): stock vs. flow, time-period slips, a household share applied to people, double counting, replacement without growth, arithmetic, unstated assumptions, missing sanity check. **Pass B** (with the answer): compares each assumption with benchmarks and works out what fixing each one alone would do. Labels the outcome (solid / sound logic, wrong facts / flawed logic / right by accident) | **Live.** Claude reads your reasoning into a tree, faithfully, mistakes included. Then, without seeing the answer, it critiques the logic and maps your steps to benchmark drivers. Arithmetic checks, scoring and what-if checks stay in code |
| Case vetter | `agents/vetter.py` | Checks a topic you suggest: is there a determinable answer, and can it be reasoned to? (see below) | **Live.** Claude searches the web for the published figure and its definition, then judges both checks. A figure counts only if it came from a page the search actually returned. Otherwise the case is logic review only |
| Reference-deck researcher | `agents/researcher.py` | Turns wrong assumptions into cards from `data/benchmarks.json` | **Live.** Before a card is made, Claude checks the benchmark with web search. A sourced figure (from a page the search returned, and within 5x of the bank's, to catch unit mix-ups) replaces the bank figure everywhere, and your review is re-scored with it in code. If nothing can be sourced, the bank figure stays, flagged as unverified |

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

**Mock limits:** check 1 only knows the 7 stand-in topics in `data/known_answers.json` (unverified figures), and check 2 uses keyword rules.

**In live mode, Claude does both checks.** For example, it found 1,358 bird species in India (the Zoological Survey of India's 2023 checklist), with a note that other checklists range from 1,211 to 1,401 depending on what counts. It found 2,906 dentists in Singapore (Singapore Dental Council, end-2025). A figure the search can't back with a page it returned is dropped, so the case becomes logic review only and can't be scored on a made-up number.

`engine.py` does all the maths in plain code: Indian and Singaporean number formats (lakh, crore, M, B, %), evaluating the tree, and the what-if checks.

## Measuring the reviewer
```bash
python3 eval_reviewer.py
```
```bash
.venv/bin/python eval_reviewer.py --live
```
These run the reviewer on 9 answers with deliberately planted mistakes (`data/planted.json`) and report what it caught, what it missed and any false alarms. The first command tests the rules; the second tests Claude.

| Reviewer | Caught | False alarms | Right verdict |
|---|---|---|---|
| Rules | 8 of 8 | 0 | 9 of 9 |
| Claude (`claude-opus-5-5`) | 8 of 8 | 2 | 9 of 9 |

**How to read these numbers:**
- **The rules' score is flattering.** I tuned them on these same 9 answers.
- **Claude never saw the test answers.** Both of its "false alarms" are the same flag: no first-time buyers in a growing market (two-wheelers and phones). That's arguably a fair point that the test didn't plant.
- **Claude also catches what the rules can't.** In one test answer it noticed that a "sanity check" only converted the answer into per-day units, and that households owning a bike isn't the same as the number of bikes.
- **Nine answers is a small test.** More planted answers are the next step.

The Progress page also counts how often you disagree with a finding.

## Running the case setter nightly
```bash
python3 -m agents.case_setter --mock
```
```bash
.venv/bin/python -m agents.case_setter
```
The first command prepares the day's set from the bank. The second also finds 2 fresh cases with Claude (about $0.40). To run it automatically, add it to a scheduled job such as cron or launchd.

To check the whole benchmark bank against sources at once (about $0.10 per benchmark):
```bash
.venv/bin/python -m agents.researcher --verify-all
```

## Data
Everything is stored locally in `data/`: `educated_guess.db` (sets, attempts, cards, disputes), `traces.jsonl` (every agent step and Claude call, shown under **Behind the scenes**), and `reviewer_eval.json` / `reviewer_eval_live.json`. Delete them to start over. The database and traces are git-ignored.

Set `EG_MODEL` to use a different Claude model.
