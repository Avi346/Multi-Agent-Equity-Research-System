# Speed and cost

First-try jobs only (one sitting, no provider error), repeat 0. Left out because the laptop slept during them: ours_r0 A08, single_r0 A07. Cost is notional, at each model's published price. Waiting on rate limits is added up over calls, and companies run in parallel, so it can be more than the clock time.

| System | Companies | Runs | Median minutes | 90th percentile minutes | Median minutes waiting on rate limits | Median cost (Rs) |
|---|---|---|---|---|---|---|
| Ours | 1 | 13 | 51.3 | 87.4 | 17.8 | 43.33 |
| Ours | 3 | 3 | 70.9 | 99.4 | 66.0 | 114.69 |
| Ours | 5 | 3 | 95.6 | 106.7 | 160.5 | 194.16 |
| Single agent | 1 | 17 | 38.6 | 71.1 | 20.2 | 32.06 |
| Single agent | 3 | 1 | 95.0 | 95.0 | 48.8 | 72.70 |
| Single agent | 5 | 3 | 82.7 | 88.8 | 46.0 | 122.44 |
| Hybrid RAG | 1 | 16 | 33.7 | 51.0 | 10.0 | 45.23 |
| Full-context | 1 | 15 | 42.9 | 59.0 | 14.2 | 134.19 |
| Closed-book | 1 | 16 | 1.6 | 2.5 | 0.0 | 1.94 |

## Time and cost by stage

| System | Stage | Model minutes (all runs) | Share of model time | Share of cost |
|---|---|---|---|---|
| Ours | investigate | 1202.9 | 60% | 58% |
| Ours | lead | 147.7 | 7% | 6% |
| Ours | plan | 122.2 | 6% | 7% |
| Ours | retry | 75.7 | 4% | 4% |
| Ours | review | 132.1 | 7% | 6% |
| Ours | verify | 339.7 | 17% | 19% |
| Single agent | lead | 174.9 | 15% | 11% |
| Single agent | retry | 101.2 | 9% | 3% |
| Single agent | single_agent | 630.9 | 55% | 63% |
| Single agent | verify | 232.1 | 20% | 23% |
| Hybrid RAG | lead | 66.1 | 13% | 8% |
| Hybrid RAG | rag | 223.6 | 43% | 58% |
| Hybrid RAG | rag_queries | 6.3 | 1% | 1% |
| Hybrid RAG | verify | 219.1 | 43% | 33% |
| Full-context | full_context | 345.9 | 52% | 82% |
| Full-context | lead | 82.4 | 12% | 4% |
| Full-context | verify | 239.4 | 36% | 14% |
| Closed-book | closed_book | 25.9 | 100% | 100% |
