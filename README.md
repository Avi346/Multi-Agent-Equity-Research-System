# Multi-Agent Equity Research System

A listed company publishes about 600 pages of filings a year. I built a team of AI agents that reads them for 18 Indian companies and answers questions about them.

AI sometimes copies the wrong number, so every figure is checked twice before it is used. Code checks that it really is on the page, and a second AI model looks it up again on its own.

**[Open the demo](https://avi346.github.io/Multi-Agent-Equity-Research-System/demo/)**

[![An answer in the demo, next to the filing page behind one of its figures](demo/preview.png)](https://avi346.github.io/Multi-Agent-Equity-Research-System/demo/)

## Is a team of agents worth it?

To find out, I also built a single agent and a RAG system, and asked all three the same questions.

| | Team | Single agent | RAG |
|---|---|---|---|
| Right answers, 12 questions about five companies each | 27 of 60 | 17 of 60 | 21 of 60 |
| Right answers, 60 mixed questions | 23 of 60 | 24 of 60 | 17 of 60 |
| **Right answers in total** | **50 of 120** | **41 of 120** | **38 of 120** |
| Answers with a wrong number | 4 | 6 | 9 |

The team did best when a question was about five companies at once. I only had 12 of those questions, so this could still be luck. On the mixed questions the single agent was just as good and needed about a third fewer AI calls. For a simple question, I would just use one agent.

I also tested the checks by putting mistakes into 102 figures on purpose, and they caught all of them. I had used the same figures while building the checks, though, and real questions were harder. In the five-company questions, 17 of the 144 figures the team used were not the ones in my answer key. The checks are also too strict. For 16 of the answers the team missed, it had found everything it needed, but the checker didn't confirm it all.

## How it works

1. A planner splits up the question and gives each company its own reader.
2. The readers work at the same time. Each one can only open the filings of its own company, and it saves every figure with the page and the line it came from.
3. Code checks that the line is really on that page, and that the number, quarter and unit fit.
4. A checker, which is a different AI model, looks for the same figure without being told the value. If both agree, the figure is confirmed.
5. If something is missing, the planner can send the readers back twice.
6. Code does the maths, and it removes any number from the answer that it can't trace back.

The single agent reads the filings of all the companies by itself. RAG searches for the 8 best pages per company and quarter and reads only those. All three use the same filings, AI models and checks.

I used Python, LangGraph, SQLite, PyMuPDF and Docker. The main model is Gemini 3.5 Flash-Lite and the checker is Nemotron 3.5 Lightning.

## Good to know

- I had tested earlier versions on the same companies and fixed things after reading their wrong answers. The questions in these two tests are new.
- AI drafted the answer keys and graded the mixed questions, without being told which system wrote an answer. Code checked that the quotes behind the answer keys are in the filings, but I haven't checked every answer by hand.
- I looked at some scores while the tests were still running. I didn't change the systems because of them.
- Some runs were cut off by a restart or an API limit, and I started them again or let them continue.
- Max, Fortis and Rainbow aren't in the five-company questions, because it isn't clear which bed count their occupancy is based on.
- The answer keys and the scoring code aren't in this repository yet. The demo shows the right answer to every question, with links to the filings.
- This is a student project and not investment advice.

## Run it yourself

You need Python 3.12, [uv](https://docs.astral.sh/uv/), Docker, and API keys for Gemini, NVIDIA and Groq. Copy `.env.example` to `.env` and put your keys in it.

```
uv sync
uv run python -m equity_research.sandbox      # builds the Docker image that runs Python code safely
uv run python -m scripts.download_helper      # downloads the filings one by one
uv run python -m equity_research.ingest       # reads the PDFs into a database
uv run python -m equity_research.xbrl         # loads the figures that companies file as data
uv run python -m scripts.ask "Was revenue growth driven by volume or by price?" --companies tvsmotor,maruti --periods FY26Q1,FY27Q1
```

To run the tests, use `uv run pytest -q`. They don't need any keys.

The system is in `equity_research/`, its instructions for the AI are in `prompts/` and `skills/`, and the single agent, RAG and all results are in `eval/`. In the code the planner is called `supervisor`, a reader is an `investigator` and the checker is the `verifier`. The filings themselves aren't here, but [data/manifest.csv](data/manifest.csv) has the link to all but three of them.
