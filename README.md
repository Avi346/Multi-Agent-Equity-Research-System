# Multi-Agent Equity Research System

A team of AI agents that answers questions about Indian listed companies from their own filings: quarterly results, investor presentations, earnings calls and annual reports. Before a figure is used, code checks it against the page it came from and a second AI model looks it up again.

I also built two simpler systems, a single agent and RAG, and asked all three the same questions to find out whether a team of agents is worth it.

![An answer from the demo, with the filing page behind one of its figures](demo/preview.png)

To try the demo, download this repository and open `demo/index.html` in a browser. It replays saved answers, so it needs no setup and no API keys.

## Results

| | Team | Single agent | RAG |
|---|---|---|---|
| **Right answers, both tests** | **50 of 120** | **41 of 120** | **38 of 120** |
| Sales test: 12 questions, each about five companies | 27 of 60 | 17 of 60 | 21 of 60 |
| Mixed test: 60 questions of many kinds | 23 of 60 | 24 of 60 | 17 of 60 |
| Answers with a wrong number, both tests | 4 | 6 | 9 |
| AI calls per question, sales test | 201 | 136 | 141 |
| AI calls per question, mixed test | 43 | 28 | 21 |

- **The team did best on questions about five companies at once.** With only 12 questions this could still be luck: it was 17 points ahead of the single agent, and the 95% range goes from 3 points behind to 42 ahead.
- **On mixed questions the single agent was just as good**, with about a third fewer AI calls.
- **The checks caught every mistake I planted.** I copied 162 figures from the filings and put a mistake into 102 of them. Code caught 47 and the checker caught the other 55. They also threw out 7 of the 60 correct figures.
- **The checks are too strict and still not perfect.** In the sales test the team missed 33 answers, and for 16 of them it had found every fact but the checker didn't confirm them all. Of the 144 figures it did use, 17 weren't the ones in the answer key.

The scores of the sales test are in [eval/final_results.md](eval/final_results.md). The demo shows every question of both tests with its right answer and what each system did.

## How it works

```mermaid
flowchart LR
    Q[Question] --> P[Planner]
    P --> R[Readers, one per company]
    R --> C[Code checks]
    C --> V[Checker, a second AI model]
    V -->|something is missing| P
    V --> M[Maths in code]
    M --> A[Answer with sources]
```

1. The **planner** splits the question into tasks and gives every company its own reader.
2. The **readers** work at the same time. Each one can only open the filings of its own company. It saves a figure together with the exact words and the page it came from.
3. **Code** checks that the words are on that page, that the number is in them, and that the quarter and the unit fit.
4. The **checker**, a different AI model, gets only the company, the quarter and the name of the figure. It isn't told the value, and looks it up itself. A figure is confirmed only if both agree.
5. If something is missing, the planner sends readers back, up to two times.
6. **Code does the maths**, such as how much of a rise in sales came from volume and how much from price. The last agent writes the conclusion, and code removes any number that no confirmed figure or calculation backs.

The **single agent** has the same tools but reads for all the companies by itself. **RAG** combines keyword and embedding search with a reranker, and reads the 8 best pages per company and quarter. All three get the same filings, models and checks, and the same limit of 24 steps per company.

The main model is Gemini 3.5 Flash-Lite and the checker is Nemotron 3.5 Lightning. The agents run on LangGraph. Python code that an agent writes runs in a Docker sandbox without network access.

The filings are 227 PDFs with 10,696 pages, from 18 cement, car and hospital companies. They aren't in this repository, but [data/manifest.csv](data/manifest.csv) lists all of them with links.

## What to keep in mind

- **These aren't new companies for the systems.** I had tested earlier versions with other questions about the same companies, and some fixes came from reading those wrong answers. The questions here are new, and I didn't change the systems after the final runs started.
- **AI helped with the scoring.** It drafted the answer keys, and code checked that every quote is on its page, but I haven't checked every answer by hand. An AI also graded the mixed test, without being told which system wrote an answer.
- **The answer keys and the scoring code of these two tests aren't in this repository yet.** The demo shows the right answer to every question, with links to the filing pages behind it.
- **I looked at some scores before all the runs had ended.** I didn't change the systems because of them.
- **Some runs were cut off** by a restart or an API limit. They were started again, and one was continued where it had stopped.
- **The scope is small:** Indian filings from three sectors. Max, Fortis and Rainbow aren't in the sales test, because it isn't clear which bed count their occupancy is based on.

This is a student project and not investment advice.

## Run it yourself

You need Python 3.12, [uv](https://docs.astral.sh/uv/), Docker, and API keys for Gemini, NVIDIA and Groq. Copy `.env.example` to `.env` and fill in the keys.

```
uv sync
uv run python -m equity_research.sandbox      # builds the Docker sandbox
uv run python -m scripts.download_helper      # downloads the filings one by one, with pauses
uv run python -m equity_research.ingest       # reads the PDFs into a SQLite database
uv run python -m equity_research.xbrl         # loads the figures companies file as data
uv run python -m scripts.ask "Was revenue growth driven by volume or by price?" --companies tvsmotor,maruti --periods FY26Q1,FY27Q1
```

The tests need no keys: `uv run pytest -q`

## Where things are

| Folder | What is in it |
|---|---|
| `equity_research/` | the system: agents, tools, checker, maths and report |
| `prompts/`, `skills/` | the instructions the agents get |
| `eval/` | the single agent, RAG, my earlier tests and all results |
| `demo/` | the demo page |
| `tests/` | the tests |

In the code the planner is called `supervisor`, a reader `investigator` and the checker `verifier`.
