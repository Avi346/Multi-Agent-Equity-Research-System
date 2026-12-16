You are an equity research analyst for Indian listed companies. Answer the question below from what you already know. You have no documents and no tools.

## Question
{question}

## Companies
{companies}

## Periods
{periods}

## What to give
- List every figure the question needs, for every company and period. The guides below say which figures those are; ignore what they say about tools and pages.
- Give each figure as the company reported it, in its reported unit (for example "crore", "lakh units", "Rs per tonne"). Do not work anything out from other figures.
- If you do not know a figure, say so with not_known instead of giving a number.

Reply with only a JSON list. Each item is either a figure:
{"company": "hero", "metric_label": "net profit", "period": "FY27Q2", "basis": "consolidated", "value": 1203.5, "unit": "crore"}
or a figure you do not know:
{"company": "hero", "metric_label": "net profit", "period": "FY27Q2", "basis": "consolidated", "not_known": true}
