# Results

## Runs graded

Repeat 1 counts only where both ours and the single agent finished it by 2026-12-21 23:59:59: 0 questions.

| System | Jobs graded | Failed (graded as they are) | Not run |
|---|---|---|---|
| Ours | 28 | 1 | none |
| Single agent | 28 | 1 | none |
| Hybrid RAG | 16 | 0 | none |
| Full-context | 16 | 0 | none |
| Closed-book | 16 | 0 | none |

## 1. Isolation scaling (headline)

PDF-only fact accuracy, ours vs the single agent, on the S1 to S4 groups. 95% intervals by cluster bootstrap over questions.

| Companies | Ours | Single agent | Ours minus single |
|---|---|---|---|
| 1 | 33% (0 to 75), n=4 | 54% (17 to 88), n=4 | -21 points (-42 to +0), n=4 |
| 3 | 43% (14 to 62), n=4 | 42% (12 to 62), n=4 | +1 points (-8 to +12), n=4 |
| 5 | 41% (15 to 68), n=4 | 55% (19 to 78), n=4 | -13 points (-46 to +10), n=4 |

**Hypothesis (ours more accurate at 5 companies): not supported: the interval includes 0.**

Secondary measures:

| Companies | Coverage, ours | Coverage, single | Wrong-company claims per run, ours | Wrong-company claims per run, single |
|---|---|---|---|---|
| 1 | 38% (0 to 100), n=3 | 50% (0 to 100), n=3 | 0.00 (0.00 to 0.00), n=4 | 0.00 (0.00 to 0.00), n=4 |
| 3 | 41% (12 to 70), n=4 | 56% (30 to 88), n=4 | 0.00 (0.00 to 0.00), n=4 | 0.00 (0.00 to 0.00), n=4 |
| 5 | 49% (19 to 82), n=4 | 58% (16 to 100), n=4 | 0.00 (0.00 to 0.00), n=4 | 0.00 (0.00 to 0.00), n=4 |

## 3. Main comparison

The 16 main questions, one company each.

| System | Answer accuracy | PDF-only fact accuracy | Coverage |
|---|---|---|---|
| Ours | 50% (25 to 75), n=16 | 50% (29 to 72), n=13 | 47% (27 to 68), n=14 |
| Single agent | 44% (19 to 69), n=16 | 55% (34 to 77), n=13 | 52% (32 to 72), n=14 |
| Hybrid RAG | 50% (25 to 75), n=16 | 51% (28 to 72), n=13 | 54% (34 to 74), n=14 |
| Full-context | 38% (12 to 62), n=16 | 50% (29 to 71), n=13 | 63% (46 to 79), n=14 |
| Closed-book | 0% (0 to 0), n=16 | 0% (0 to 0), n=13 | 0% (0 to 0), n=14 |

Answer accuracy by group:

| System | Type A | Type B | Normal | Hard |
|---|---|---|---|---|
| Ours | 62% (25 to 88), n=8 | 38% (12 to 75), n=8 | 70% (40 to 100), n=10 | 17% (0 to 50), n=6 |
| Single agent | 38% (12 to 75), n=8 | 50% (12 to 88), n=8 | 50% (20 to 80), n=10 | 33% (0 to 67), n=6 |
| Hybrid RAG | 50% (12 to 88), n=8 | 50% (12 to 88), n=8 | 60% (30 to 90), n=10 | 33% (0 to 67), n=6 |
| Full-context | 50% (12 to 88), n=8 | 25% (0 to 62), n=8 | 50% (20 to 80), n=10 | 17% (0 to 50), n=6 |
| Closed-book | 0% (0 to 0), n=8 | 0% (0 to 0), n=8 | 0% (0 to 0), n=10 | 0% (0 to 0), n=6 |

Closed-book gave a number instead of saying it does not know for 0% (0 to 0), n=16 of questions.

## Disputed claims

Claims the verifier still disagreed with after the retry; left out of accuracy.

| System | Disputed | Usable | Disputed rate |
|---|---|---|---|
| Ours | 12 | 233 | 4.9% |
| Single agent | 10 | 231 | 4.1% |
| Hybrid RAG | 15 | 131 | 10.3% |
| Full-context | 18 | 169 | 9.6% |
| Closed-book | 0 | 0 | no claims |

## 2. Verifier on vs off

Planted claims, by the layer that stopped them:

| Error | Claims | Citation check | Value check | Verifier | Passed | Waiting for the verifier |
|---|---|---|---|---|---|---|
| wrong_page | 17 | 17 | 0 | 0 | 0 | 0 |
| off_by_10_percent | 17 | 0 | 17 | 0 | 0 | 0 |
| wrong_year | 17 | 0 | 0 | 0 | 0 | 17 |
| wrong_basis | 17 | 0 | 0 | 0 | 0 | 17 |
| unit_scale | 17 | 0 | 0 | 0 | 0 | 17 |
| wrong_column | 17 | 0 | 0 | 0 | 0 | 17 |
| none | 60 | 0 | 0 | 0 | 0 | 60 |

Code check: all wrong-page and off-by-10% claims were stopped by write_claim, as designed.

| | Verifier off | Verifier on |
|---|---|---|
| Caught: wrong year, basis, unit scale, column | 0% of 68 | waiting for the verifier |
| Wrongly rejected: unchanged claims | 0% of 60 | waiting for the verifier |

Real claims from the runs, checked against the filed XBRL figures (each mismatch reviewed by the author):

- wrong claims: 0, caught by the verifier: 0
- right claims the verifier did not accept: 31 of 284 (11%)
- retries: 0 fixed an error, 0 broke a right claim, 0 changed nothing

## 4a. Free-form

Run: FF01; not run: FF02, FF03, FF04, FF05, FF06, FF07, FF08, FF09, FF10.

- key facts present (reviewed by hand): 1 of 2 (50%); 0 facts waiting for review
- unsupported numbers: 3 in first drafts, 0 left after the rewrite and removed by code, so none reach a report
- "not disclosed" accuracy (FF09, FF10): in the key facts above when they ran

## 4b. Router

Route, type, companies and periods all match, and it stops when it should: 10 of 10 (10 run). R09 must go out of scope; R10 must stop on Apollo, which is not in the data.

| Question | Result |
|---|---|
| R01 | right |
| R02 | right |
| R03 | right |
| R04 | right |
| R05 | right |
| R06 | right |
| R07 | right |
| R08 | right |
| R09 | right |
| R10 | right |

## Supervisor activity (ours, repeat 0)

Medians per run, with the total in brackets.

| Companies | Runs | Follow-up rounds | Leads raised | Leads followed | Facts recovered after round 1 |
|---|---|---|---|---|---|
| 1 | 20 | 1 (19) | 0 (0) | 0 (0) | 0 (4) |
| 3 | 4 | 1 (3) | 0 (1) | 0 (0) | 0 (1) |
| 5 | 4 | 1 (5) | 0.5 (2) | 0 (0) | 0 (0) |
