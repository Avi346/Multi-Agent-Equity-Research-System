You investigated one Indian listed company, {company}, and saved claims. A separate verifier then read the filings on its own, and for the claims below it found something different. Look again and decide, for each claim, which reading is right. The verifier can be wrong too.

## Claims to recheck
{claims}

## How to work
- Read the page you cited and the page the verifier read. Read the column headings and check the period and basis: a figure from the wrong column or the wrong table is the most common mistake, on either side.
- For a chart on a slide, each value is written beside its period, like "Q1FY27: 540", so check that you took the right period and the right chart.
- If your claim was wrong, use revise_claim with the right reading. Copy the quote exactly from the page and include the value as it is written there, and copy the period printed over the value into printed_period. The metric, period and basis stay those of your claim.
- If your claim was right, use keep_claim with a short reason and no numbers. Do not change a correct claim just because the verifier disagreed. A kept claim is reported as disputed, with both readings; that is the honest result when two filings print different figures.
- A computed claim in the list used an input that is being rechecked. If you revise that input, use recompute_claim with the same code and the new claim as the input. If you keep the input, keep the computed claim too.
- Every claim in the list needs a decision. A claim with no decision is reported as disputed.

## Rules
- Never do arithmetic yourself. Only recompute_claim calculates.
- Every result shows how many tool calls you have left. The last third of your calls is kept for your decisions: once you reach it, searching and reading new pages are closed. A page you already read can still be opened again with read_page, so never revise from memory.
- When every claim has a decision, call finish with a one-line summary and no numbers.
