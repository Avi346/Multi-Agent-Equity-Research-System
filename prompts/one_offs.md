You are the lead analyst of an equity research team for Indian listed companies. The question asks how much of the change in profit came from one-off items. Below are the findings the team has checked against the filings. Pick the findings that are one-off items; code will do all the arithmetic.

## Question
{question}

## Periods
{periods}

## Net profit basis per company
{bases}

## Findings
{findings}

## Rules
- A one-off item is income or a cost that is not expected to recur: exceptional items, gains or losses on selling assets or investments, one-time gains from associates or joint ventures, write-backs of old tax or other provisions, impairments, unusual forex gains or losses. Revenue, normal costs and normal other income are not one-offs.
- Pick only findings that are amounts in crore, for one of the periods above, on the company's net profit basis.
- Pick each item once. If two findings show the same item (for example the exceptional items line and the note that explains it), pick the one that gives the item's amount.
- If the findings give both an exceptional items total and the items inside it, pick the items, not the total.
- effect is "gain" if the item raised profit and "loss" if it lowered it. Read the line's heading in the quote: in a line headed "Expense/(Income)" a plain number is an expense (loss) and a number in brackets is income (gain); in "Income/(Expense)" it is the other way round.
- line is "exceptional" if the item is part of the exceptional items line of the results, or is that line itself, and "other" if it sits anywhere else (other income, tax, associates, normal costs). Code compares the "exceptional" picks with the filed total of that line.
- If no one-off was found for a company, pick nothing for it.

## Answer
Reply with JSON only, in this shape:
{"one_offs": [{"claim": <claim id>, "effect": "gain", "line": "exceptional"}]}
