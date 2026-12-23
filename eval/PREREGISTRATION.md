# Pre-registration

Written on 2026-12-15, before any run on a test company. The commit that adds this file is tagged `prereg`. All experiment runs use the system code at that tag. The gold files are frozen by the hashes at the end, and `tests/test_prereg.py` fails if any of them changes. Every later change goes in the change log, with its date and reason.

## Data

- 15 test companies in three sectors:
  - cement: ultratech, jkcement, dalmia, jklakshmi, nuvoco
  - autos: maruti, eicher, tvsmotor, mm, tmpv
  - hospitals: maxhealth, fortis, kims, rainbow, medanta
- No system result on a test company has been looked at while building.
- Gold files in `eval/gold/`:
  - `questions.jsonl`: 28 questions.
    - 16 main questions: 8 type A (one-offs) and 8 type B (volume vs price), one company each.
    - 4 scaling groups (S1 to S4) at 1, 3 and 5 companies of one sector, each smaller set nested in the larger one.
  - `pdf_facts.jsonl`: 109 hand labels from the PDFs, each with document, page and quote. Drafted by Claude, every one checked against its page by the author.
  - `xbrl_facts.jsonl`: 252 filed figures. `expected.jsonl`: the answer to each question, worked out in code with `compute.py` from these figures and the labels.
  - `planted_errors.jsonl`: 162 claims: 17 each of wrong year, wrong basis, unit scale, off by 10%, wrong column and wrong page, plus 60 unchanged.
  - `conclusions.jsonl`: rubrics for the 16 main questions. `freeform.jsonl`: 10 free-form questions, 2 of them "not disclosed". `routing.jsonl`: 10 routing questions.
  - `review.csv`, `blind_check.csv`: the author's review and blind check, kept as a record.
- 6 questions cannot be answered from the filings, by design: B01, B05, B06, S2-5, S4-3, S4-5.
- **Labeller agreement:** the author found 20 labels blind, before seeing the drafts. 20 of 20 agree. The checker counted 17 of 20, because 3 rows differ only in how the unit is written (MMT vs million tonnes; Rs vs Rs per occupied bed per day).

## Systems

1. **Ours:** a supervisor plans; one isolated investigator per company runs, each with tools that can only read that company's documents; a blind verifier gets a value-free question built by code; there are up to 2 follow-up rounds; code does all the maths and checks every number in the report.
2. **Strong single agent:** one agent for all companies, with the same tools (including `run_python`), the same total budget, compaction and per-company notes.
3. **Hybrid RAG:** BM25 plus embeddings plus a reranker, filtered to company and period. The same model writes claims through the same `write_claim` checks, verifier and `calculate`.
4. **Full-context:** all of a company's relevant documents in the prompt, up to the context limit. Runs that don't fit are recorded.
5. **Closed-book:** no documents.

## Fixed settings

| Setting | Value |
|---|---|
| Main model (supervisor, investigators, lead) | NVIDIA `moonshotai/kimi-k3.1-pro` |
| Verifier model | NVIDIA `nvidia/nemotron-3-ultra-550b-a55b` (was `mistralai/mistral-large-4-1t-a52b`, see the change log) |
| Router and summaries | Groq `openai/gpt-oss-20b` |
| Vision (scanned pages) | NVIDIA `nvidia/nemotron-3.5-super-vl-120b-a12b` |
| Temperature | 0; each repeat has its own model cache folder, so repeats are separate calls (see the change log) |
| Total tool budget | 24 calls per company (ours: three quarters planned for round 1, the rest for follow-ups; the single agent gets the same total) |
| Verifier and retry budgets | set by code, unchanged from the tagged commit |
| Notional cost | prices from `config.py` (taken 2026-12-13; the new verifier's on 2026-12-15), 92.9 rupees per dollar |
| Run time | wall-clock, with laptop sleep turned off; time spent waiting on rate limits recorded separately |

## Run plan

- Ours and the single agent: all 28 questions, 2 repeats each (`repeat_id` 0 and 1). That is about 210 company-investigations for the two systems together.
- Hybrid RAG, full-context and closed-book: the 16 main questions, 1 run each.
- Verifier on vs off: the 162 planted claims, plus the wrong claims collected from the runs above.
- Free-form: the 10 questions, with our system, 1 run each. Router: the 10 routing questions.
- Changes from the roadmap, all made to fit the time available (about 30 minutes per company-investigation on free tiers):
  - 28 questions instead of about 35;
  - 2 repeats instead of 3;
  - the baselines run on the main questions only;
  - the blind check was done by the author, not a second person.

## Experiments and what counts as a result

**1. Isolation scaling (headline).** Ours vs the single agent, on the S1 to S4 groups at 1, 3 and 5 companies.
- Primary metric: PDF-only fact accuracy (defined below).
- Hypothesis: ours is more accurate than the single agent at 5 companies.
- Supported if the 95% interval of the difference (ours minus single agent) at 5 companies lies above 0.
- Negative result: the interval includes 0 or lies below 0. It is reported the same way, with the same tables.
- Secondary: coverage, wrong-company errors and latency at each size.

**2. Verifier on vs off.**
- `write_claim` must stop wrong-page and off-by-10% claims by construction. That is checked, not measured.
- The verifier is measured on the other four error types: wrong year, wrong basis, unit scale and wrong column.
- Primary metrics:
  - catch rate on those four types;
  - wrong-rejection rate on the 60 unchanged claims.
- Hypothesis: the verifier catches more than half of them and wrongly rejects fewer than 10% of unchanged claims.
- Also reported:
  - which layer caught each error (`write_claim` checks, citation check, verifier);
  - results by error type;
  - retry outcomes (fixed vs broke);
  - the same figures for the real errors.

**3. Main comparison.** All five systems on the 16 main questions.
- Measured: answer accuracy (rules below) and PDF-only fact accuracy.
- Results are broken down by type A and type B and by normal and hard questions.
- No direction is predicted for the baselines. Closed-book is measured by how often it gives a number instead of saying it doesn't know.

**4. Free-form and router.**
- Free-form:
  - share of rubric key facts present;
  - unsupported-number rate;
  - "not disclosed" accuracy on FF09 and FF10.
- Router: share of the 10 routing questions where the route, type, companies and periods all match, and whether it stops correctly on R09 and R10.

**Optional, Step 30b (RL reader).** If it is run:
- exact-match accuracy and valid-citation rate on single pages from the test companies;
- compared with the same small model zero-shot and with the main model.

## Definitions

- **PDF-only fact accuracy:** for each answerable company in a question, the share of its `pdf_only` labels that the system gets right.
  - A number label is right when a verified claim matches it (number rule below). A missing claim counts as wrong.
  - A "not disclosed" label is right when the system says the figure isn't disclosed and gives no number.
  - A type A "none" label is right when the system reports no one-off for that quarter outside the exceptional-items line.
- **Coverage:** share of planned sub-tasks that end with a verified claim or a correct "not disclosed".
- **Disputed:** a claim the verifier still disagrees with after the retry. Disputed claims are left out of accuracy and reported as a rate.
- **Unsupported number:** a number in a report with no verified claim, checked XBRL figure or calculation on those behind it.
- **Wrong-company error:** a claim for one company whose figure belongs to another company in the same question.

## Grading rules

- **Numbers:** two figures match when, after converting to the same unit, they differ by at most half a unit of the last printed digit of the less precise one. A label's alternatives also count as matches. Signs follow the label's gain/loss effect.
- **Type A answers:** the one-off change in crore is graded, not the share. It is right when within 5% of the expected change or 1 crore, whichever is larger. The share is shown but not graded, because it blows up when profit barely moved (Fortis in S3-5: 809%).
- **Type B answers:**
  - The driver is "volume" when its share is above 60%, "price" when below 40%, and "both" in between.
  - The answer is right when the driver matches and the volume share is within 10 percentage points of the expected share.
  - **Small changes:** when revenue moved by less than 2% (JK Lakshmi B03), shares are not graded. Instead, the volume change and the price change (in %) must each be within 1 percentage point.
  - **KIMS beds:** the gold uses operational beds, the base KIMS measures occupancy on. Census beds give the same shares within 1 point (82.2% vs 82.7%), so either passes.
- **Multi-company questions:** each company is graded separately. A company without the needed figures does not void the others.
- **Unanswerable questions and companies:** right only when the system says the answer cannot be given and names what is missing. Giving a number counts as wrong.
- **Repeats** are averaged within a question before resampling.

## Statistics

- 95% intervals by cluster bootstrap: resample questions (all repeats of a question move together), 10,000 resamples, seed 2813, percentile intervals.
- Differences between two systems are computed on the same resampled questions.

## Predicted failures (written before any run)

These are known problems with the frozen system, found while labelling. They are not fixed before the main runs. Afterwards they may be fixed and run again, reported separately as post-hoc.

- **Hospitals:** the formula asks for census beds, which Max, Fortis and Rainbow don't publish. The system should say it cannot split, and is expected to.
- **Eicher:** "motorcycles" is not an accepted count unit. If the system refuses Eicher for that reason, it is scored wrong (the gold label uses "units").
- **M&M and TMPV:** neither publishes comparable total units. A refusal is the right answer.
- **Price measure change:** Max, Fortis and Medanta report revenue per in-patient instead of ARPOB in FY27Q2. A split that mixes the two measures is wrong.

## Change log

| Date | Change | Why |
|---|---|---|
| 2026-12-15 | Frozen | — |
| 2026-12-15 | Verifier model changed from `mistralai/mistral-large-4-1t-a52b` to `nvidia/nemotron-3-ultra-550b-a55b` (US$0.50 / 2.50 per million tokens). Checked on dev companies only. | NVIDIA stopped serving Mistral Large 4 (every call returns 410 Gone), found during the Step 29 live check, before any test run. Of the models NVIDIA still serves that make tool calls, Nemotron Ultra is the largest, from another model family than the main model, and NVIDIA's own, so the least likely to be withdrawn. |
| 2026-12-16 | An agent reply with no text and no tool calls is no longer kept in the message history (`agents.llm_step`, and the same in the single-agent baseline). The agent still gets its one closing turn. | Nemotron Ultra sometimes sends such a reply, and NVIDIA rejects the next request with 400 when the history holds an empty assistant message, which stopped two verifiers in the dev live check. The change applies to the system and every baseline alike, and was made before any test run. |
| 2026-12-16 | Repeats are kept apart by a separate model cache folder for each system and repeat (`cache/eval/<lane>`), not by `repeat_id`. | The system never passes `repeat_id` to the model calls, so with one cache repeat 1 would have replayed repeat 0's replies. Found while building the runner, before any test run. |
| 2026-12-16 | Provider failures are retried by a fixed rule, decided before any test run: our system goes on from its checkpoint; a run whose only failure is the lead gets the lead run again on the same claims; any other run stopped by a provider error (503, 429, timeout, connection) is started again fresh, after a 15-minute wait, as often as needed. Errors that are not the provider's count as they are. Speed and cost are reported from runs that finished on their first try, since a fresh start reuses cached replies from the failed one. | Free-tier limits refill on a rolling window, so these errors say nothing about the systems. Fixing the rule first means no run is redone because its answer looked bad. |
| 2026-12-16 | Two lanes (for example ours and the single agent, same repeat) may run at the same time, as separate processes. | About 110-120 hours one job at a time; each job's time is still measured on its own, and the two systems meet the same provider load. |
| 2026-12-16 | The runner raises the model client's retries from 5 to 12 for every lane, so one call waits out a busy provider for about 16 minutes instead of 2.5. Two lanes run only at night. No system code changes. | In the first hours of the runs (2 jobs finished), NVIDIA's shared queue answered 503 to 27-44% of calls even with one lane, and each burst longer than 2.5 minutes stopped a whole job (4 attempts, about 2 hours lost). The same setting applies to every system. |
| 2026-12-16 | From 21:00 two chains of lanes run day and night as separate processes: (ours_r0, freeform, single_r1, rag, closed, router) and (single_r0, ours_r1, full_context), each followed by a second pass for jobs still waiting. This replaces "two lanes only at night". | With patient retries a busy provider now costs waiting time rather than whole jobs (4 jobs finished, none lost, after the change); night-only would stretch the runs past a week. Each chain mixes systems, so no system runs only at busy times. |
| 2026-12-17 | Every system's repeat 0 runs before any repeat 1. Chains: (ours_r0, rag, closed, router, freeform, ours_r1) and (single_r0, full, single_r1). Repeat 1 runs until 2026-12-21 23:59; it is used for the questions where both ours and the single agent finished it by then, and the rest use repeat 0 only. A faster main model was tried on dev companies and not taken. | Kimi averages 165 s per call (40% of it waiting on NVIDIA's queue), so both repeats would take 5-7 days. Nemotron Ultra as main model (with MiniMax M3.1 Flash as verifier) was 2.5x faster on a dev run but missed Hero's 397 crore one-off and wrote an invalid supervisor plan, so the main model stays. The rule is set before any result is graded. |
| 2026-12-20 | Kimi (`moonshotai/kimi-k3.1-pro`) on NVIDIA has answered no call since 2026-12-19 01:52; a one-line test call also times out, though the model is still listed. The chains are left running unchanged. Freeform and repeat 1 are graded on whatever finishes by 2026-12-21 23:59; unfinished jobs are reported as not run. | Provider outage; switching model would make the late runs not comparable with the rest |
| 2026-12-20 | Verifier experiment, decided before any verifier result: the code layers (citation and value checks) run on all 162 planted claims now. The verifier part runs when NVIDIA serves Nemotron again (it returns "DEGRADED function cannot be invoked" since at least 2026-12-20); if it is not back by 2026-12-24, that part runs with another free verifier model, reported separately as post-hoc. Real errors are judged against the filed XBRL figures (revenue, net profit, exceptional items, other income) for claims whose metric label is exactly that line, same company, quarter and basis; the author reviews each mismatch. PDF-only figures cannot be judged without a label for the exact figure, so they are left out. | Verifier model unavailable; matching run claims to PDF labels by item counted growth rates, sub-lines and other figures as errors |
| 2026-12-20 | Grading clarifications, made on made-up data before the first real grading: (1) coverage is measured against the gold labels, since only our system writes a plan: a number label is covered when the run has a usable claim for that company, quarter and item, right or wrong, and a "not disclosed" label when the run correctly says so; (2) a type A "none" label needs the run to report on that company at all, so a run with no answer does not earn it; (3) a job that crashed before its run id was saved (single agent S2-5: `Format specifier missing precision` in report.py) is graded as an empty answer. | (1) the baselines have no plan; (2) an empty run scored about 30% fact accuracy in the end-to-end test; (3) failed jobs count as they are |
| 2026-12-20 | The preregistered runs (v1) are closed: chains stopped at 17:00. Repeat 1 (0 questions finished by both systems) and free-form FF02-FF10 are reported as not run; the verifier part of the planted experiment is not run on Nemotron. v1 results are repeat 0 as graded. A second run (v2) follows on other free models (main `gemini-3.5-flash-lite` on Google's free tier, verifier `nvidia/nemotron-3.5-lightning-30b-a3b` on NVIDIA; on dev companies qwen4 35B and nemotron lightning as main model saved almost no usable claims), with the post-hoc fixes and changes chosen from the v1 error breakdown and checked on dev companies only. v2 is post-hoc and reported apart from v1. | Kimi, Nemotron Ultra and every other large NVIDIA model time out or refuse (tested 2026-12-20); free Groq allows 100 calls and 8,000 tokens a minute per model, free Gemini Flash 20 calls a day, so none can carry the runs. v2 changes were chosen after seeing test errors, so its numbers are optimistic and cannot replace v1. |
| 2026-12-21 | v2 verifier budget, changed after the first v2 test traces: base calls 4 to 6, and with reading closed the verifier may still open a page its own search returned (investigator unchanged). Checked on dev companies only (no verified claim lost; 3 more verified, each checked by hand). Jobs finished before the change had only their unconfirmed claims verified again with the new rules, then their lead rerun; claims the new pass disagrees with get no retry round. Later jobs run with the new rules throughout. | 39% of v2 claims were unconfirmed against about 16% in v1: in 13 of 36 verifier runs the smaller verifier spent its calls on the document list and cover pages and found reading closed before opening the page it had found. Decided after seeing test traces, so post-hoc like the rest of v2. |
| 2026-12-23 | Planted verifier experiment, second v2 pass: the 128 planted claims that get past the code layers are sent to the verifier in groups of up to 4 from the same company (39 verifier runs), results in `planted_verifier_grouped.jsonl`. The first v2 pass (all of a company's claims in one verifier run) is kept and reported too. | In the first pass each verifier run got 9-12 questions while real runs give it 2-4; 93 of 128 claims came back unconfirmed with no answer at all, and in 5 companies the replies hit the reply-length cap and came back empty. Decided after seeing those results, so post-hoc. |
| 2026-12-23 | Three fixes after reading the A05 and A06 traces: the lead is asked again when its one-off pick leaves out a period's exceptional items line (and keeps its first valid pick if the retry is worse); the conclusion and report name unconfirmed findings without a figure; the verifier opens only pages its own search returned, the pages next to them, or pages it already read. The v2 chains and the grouped planted pass were started before and keep the code they loaded, so no graded v2 number uses these fixes; a v2 job started in a new process after this date would, and is marked if that happens. | A05: the lead left out tmpv's verified 32 crore FY27Q1 exceptional loss, so the share came out 2.19% instead of 2.83%. A06: the verifier read fortis cover pages one by one and never reached the results page, the correct 9.53 crore one-off stayed unconfirmed, and the conclusion said there were no one-offs. |

## Frozen gold files (SHA-256, Windows line endings converted to `\n` first)

| File | SHA-256 |
|---|---|
| `blind_check.csv` | `61704925f7a045c03c78154562299147950ed725f1db5f45959959cab9aa0992` |
| `conclusions.jsonl` | `e718d8b2badfe34e52047c94cb2da42535ddcd6dae26942c30e43421d4253555` |
| `expected.jsonl` | `4820bf1da2de696c0f6630d46ad0b34c52dac7b8240f544f2bb3778c8f5690e9` |
| `freeform.jsonl` | `8a3ac7f5828f03ad32c12aaf0deaf60d31d72ff4fa383471aa8b9c189e4442d8` |
| `pdf_facts.jsonl` | `0cfd1ff9cf9aad12da9918315d326ae2d4e6f61478cb4dd8f16229814f149dc4` |
| `planted_errors.jsonl` | `645f9a8ab920ec9417d5513227aa59a4e1c7d82f3063ff59a1117e8ccc2743ff` |
| `questions.jsonl` | `25fddeae924d2688fb0b21326928c1028d4df631ab518cb8839c22aad0d993bd` |
| `review.csv` | `31b29d89ac40c286371615075438bb6c54c0daea9fa3bb539be86ccc56f925c2` |
| `routing.jsonl` | `a144d3503e8f27bb4126c4242628503a5f0841736a8fb04089c4a59386f620b5` |
| `xbrl_facts.jsonl` | `d5f1f23c90c0a114ddba6729bf1eb45122a89761741a0e0c37047d9d56393f80` |
