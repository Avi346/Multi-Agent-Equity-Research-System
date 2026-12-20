# Error breakdown

Every PDF-only label graded wrong, repeat 0, sorted by cause by code that compares the run's claims with the gold. "Verifier" is the final status of the claim behind the failure (blank: no claim).

| Cause | Ours | Single agent | Hybrid RAG | Full-context |
|---|---|---|---|---|
| missed | 41 | 26 | 8 | 6 |
| said not disclosed | 2 | 0 | 0 | 0 |
| right value, not accepted | 7 | 11 | 7 | 13 |
| wrong period | 0 | 0 | 0 | 0 |
| unit or scale | 1 | 1 | 1 | 0 |
| total instead of items | 6 | 6 | 2 | 0 |
| wrong company | 0 | 1 | 0 | 0 |
| different value | 15 | 9 | 2 | 1 |
| number where none is disclosed | 0 | 0 | 0 | 0 |
| one-off where there is none | 3 | 4 | 0 | 1 |
| no answer for the company | 4 | 6 | 0 | 0 |

## Known problems outside the labels

- single agent S2-5 crashed in report.py (`Format specifier missing precision`, a negative precision); fixed post-hoc on branch posthoc-fixes
- repeat 1 and 9 of 10 free-form questions were not run: NVIDIA stopped answering Kimi on 2026-12-19

## All failures

| System | Question | Label | Company | Period | Item | Gold | Cause | Verifier |
|---|---|---|---|---|---|---|---|---|
| Ours | A01 | F038 | ultratech | FY27Q1 | one_off | 43.23 | total instead of items | verified |
| Ours | A01 | F039 | ultratech | FY27Q1 | one_off | -29.98 | total instead of items | verified |
| Ours | A02 | F010 | jkcement | FY26Q3 | one_off | 47.8 | different value | verified |
| Ours | A02 | F011 | jkcement | FY26Q4 | one_off | None | missed |  |
| Ours | A05 | F034 | tmpv | FY26Q4 | one_off | 77 | no answer for the company |  |
| Ours | A05 | F035 | tmpv | FY26Q4 | one_off | -188 | no answer for the company |  |
| Ours | A05 | F036 | tmpv | FY26Q4 | one_off | 1 | no answer for the company |  |
| Ours | A05 | F037 | tmpv | FY27Q1 | one_off | 32 | no answer for the company |  |
| Ours | A08 | F021 | kims | FY27Q2 | one_off | 8 | unit or scale | verified |
| Ours | B02 | F041 | dalmia | FY27Q1 | volume | 7.6 | right value, not accepted | unconfirmed |
| Ours | B02 | F042 | dalmia | FY27Q1 | price | 5098 | right value, not accepted | unconfirmed |
| Ours | B02 | F044 | dalmia | FY27Q2 | price | 5042 | said not disclosed | verified |
| Ours | B03 | F056 | jklakshmi | FY26Q4 | price | 4495 | missed |  |
| Ours | B03 | F057 | jklakshmi | FY27Q1 | volume | 35.98 | right value, not accepted | unconfirmed |
| Ours | B03 | F058 | jklakshmi | FY27Q1 | price | 4843 | missed |  |
| Ours | B04 | F106 | tvsmotor | FY26Q3 | volume | 15.44 | missed |  |
| Ours | B07 | F075 | medanta | FY27Q1 | beds | 3037 | missed |  |
| Ours | B07 | F076 | medanta | FY27Q1 | occupancy | 62.6 | missed |  |
| Ours | B07 | F077 | medanta | FY27Q1 | price | 70244 | missed |  |
| Ours | B07 | F078 | medanta | FY27Q1 | occupied_beds | 1902 | missed |  |
| Ours | B07 | F113 | medanta | FY26Q4 | beds | 2950 | missed |  |
| Ours | B07 | F114 | medanta | FY26Q4 | occupancy | 60.9 | missed |  |
| Ours | B07 | F115 | medanta | FY26Q4 | price | 66687 | missed |  |
| Ours | B07 | F116 | medanta | FY26Q4 | occupied_beds | 1795 | missed |  |
| Ours | B08 | F110 | ultratech | FY26Q2 | price | 5076 | missed |  |
| Ours | B08 | F112 | ultratech | FY27Q2 | price | 5176 | missed |  |
| Ours | S1-3 | F029 | nuvoco | FY27Q1 | none | None | one-off where there is none |  |
| Ours | S1-3 | F001 | dalmia | FY27Q1 | one_off | 177 | different value | verified |
| Ours | S1-3 | F002 | dalmia | FY27Q1 | one_off | 5 | different value | verified |
| Ours | S1-3 | F003 | dalmia | FY27Q2 | one_off | 282 | different value | verified |
| Ours | S1-3 | F004 | dalmia | FY27Q2 | one_off | 57 | different value | verified |
| Ours | S1-5 | F029 | nuvoco | FY27Q1 | none | None | one-off where there is none |  |
| Ours | S1-5 | F001 | dalmia | FY27Q1 | one_off | 177 | total instead of items | verified |
| Ours | S1-5 | F002 | dalmia | FY27Q1 | one_off | 5 | total instead of items | verified |
| Ours | S1-5 | F003 | dalmia | FY27Q2 | one_off | 282 | total instead of items | verified |
| Ours | S1-5 | F004 | dalmia | FY27Q2 | one_off | 57 | total instead of items | verified |
| Ours | S2-1 | F045 | eicher | FY26Q4 | volume | None | right value, not accepted | unconfirmed |
| Ours | S2-1 | F046 | eicher | FY27Q1 | volume | 332940 | missed |  |
| Ours | S2-3 | F045 | eicher | FY26Q4 | volume | None | said not disclosed | verified |
| Ours | S2-3 | F046 | eicher | FY27Q1 | volume | 332940 | missed |  |
| Ours | S2-5 | F045 | eicher | FY26Q4 | volume | None | missed |  |
| Ours | S2-5 | F046 | eicher | FY27Q1 | volume | 332940 | missed |  |
| Ours | S2-5 | F067 | maruti | FY26Q4 | volume | 676209 | right value, not accepted | unconfirmed |
| Ours | S2-5 | F068 | maruti | FY27Q1 | volume | 682724 | right value, not accepted | unconfirmed |
| Ours | S2-5 | F107 | tvsmotor | FY26Q4 | volume | 15.6 | right value, not accepted | unconfirmed |
| Ours | S3-1 | F017 | kims | FY26Q4 | one_off | 74 | different value | verified |
| Ours | S3-1 | F018 | kims | FY26Q4 | one_off | 35 | different value | verified |
| Ours | S3-3 | F017 | kims | FY26Q4 | one_off | 74 | missed |  |
| Ours | S3-3 | F018 | kims | FY26Q4 | one_off | 35 | missed |  |
| Ours | S3-3 | F019 | kims | FY27Q1 | none | None | one-off where there is none |  |
| Ours | S3-3 | F032 | rainbow | FY26Q4 | one_off | 129.5 | different value | verified |
| Ours | S3-5 | F017 | kims | FY26Q4 | one_off | 74 | missed |  |
| Ours | S3-5 | F018 | kims | FY26Q4 | one_off | 35 | missed |  |
| Ours | S3-5 | F032 | rainbow | FY26Q4 | one_off | 129.5 | different value | verified |
| Ours | S3-5 | F008 | fortis | FY27Q1 | one_off | 953 | different value | verified |
| Ours | S3-5 | F117 | fortis | FY26Q4 | one_off | -9 | different value | verified |
| Ours | S4-1 | F059 | kims | FY27Q1 | beds | 5639 | missed |  |
| Ours | S4-1 | F060 | kims | FY27Q1 | occupancy | 49.0 | missed |  |
| Ours | S4-1 | F061 | kims | FY27Q1 | price | 47200 | missed |  |
| Ours | S4-1 | F062 | kims | FY27Q1 | occupied_beds | 2761 | missed |  |
| Ours | S4-1 | F063 | kims | FY27Q2 | beds | 5605 | different value | verified |
| Ours | S4-1 | F064 | kims | FY27Q2 | occupancy | 54.3 | missed |  |
| Ours | S4-1 | F065 | kims | FY27Q2 | price | 48277 | missed |  |
| Ours | S4-1 | F066 | kims | FY27Q2 | occupied_beds | 3045 | missed |  |
| Ours | S4-3 | F059 | kims | FY27Q1 | beds | 5639 | missed |  |
| Ours | S4-3 | F060 | kims | FY27Q1 | occupancy | 49.0 | missed |  |
| Ours | S4-3 | F061 | kims | FY27Q1 | price | 47200 | missed |  |
| Ours | S4-3 | F062 | kims | FY27Q1 | occupied_beds | 2761 | missed |  |
| Ours | S4-3 | F063 | kims | FY27Q2 | beds | 5605 | different value | verified |
| Ours | S4-3 | F064 | kims | FY27Q2 | occupancy | 54.3 | missed |  |
| Ours | S4-3 | F065 | kims | FY27Q2 | price | 48277 | missed |  |
| Ours | S4-3 | F066 | kims | FY27Q2 | occupied_beds | 3045 | missed |  |
| Ours | S4-5 | F059 | kims | FY27Q1 | beds | 5639 | different value | verified |
| Ours | S4-5 | F060 | kims | FY27Q1 | occupancy | 49.0 | missed |  |
| Ours | S4-5 | F062 | kims | FY27Q1 | occupied_beds | 2761 | missed |  |
| Ours | S4-5 | F063 | kims | FY27Q2 | beds | 5605 | different value | verified |
| Ours | S4-5 | F064 | kims | FY27Q2 | occupancy | 54.3 | missed |  |
| Ours | S4-5 | F065 | kims | FY27Q2 | price | 48277 | missed |  |
| Ours | S4-5 | F066 | kims | FY27Q2 | occupied_beds | 3045 | missed |  |
| Single agent | A02 | F011 | jkcement | FY26Q4 | one_off | None | missed |  |
| Single agent | A04 | F005 | eicher | FY27Q1 | none | None | one-off where there is none |  |
| Single agent | A04 | F006 | eicher | FY27Q2 | none | None | one-off where there is none |  |
| Single agent | A05 | F034 | tmpv | FY26Q4 | one_off | 77 | total instead of items | verified |
| Single agent | A05 | F035 | tmpv | FY26Q4 | one_off | -188 | total instead of items | verified |
| Single agent | A05 | F036 | tmpv | FY26Q4 | one_off | 1 | unit or scale | verified |
| Single agent | A05 | F037 | tmpv | FY27Q1 | one_off | 32 | right value, not accepted | superseded |
| Single agent | A08 | F021 | kims | FY27Q2 | one_off | 8 | different value | verified |
| Single agent | B02 | F041 | dalmia | FY27Q1 | volume | 7.6 | right value, not accepted | superseded |
| Single agent | B02 | F042 | dalmia | FY27Q1 | price | 5098 | right value, not accepted | unconfirmed |
| Single agent | B02 | F044 | dalmia | FY27Q2 | price | 5042 | right value, not accepted | unconfirmed |
| Single agent | B04 | F106 | tvsmotor | FY26Q3 | volume | 15.44 | missed |  |
| Single agent | B04 | F107 | tvsmotor | FY26Q4 | volume | 15.6 | missed |  |
| Single agent | B07 | F075 | medanta | FY27Q1 | beds | 3037 | missed |  |
| Single agent | B07 | F076 | medanta | FY27Q1 | occupancy | 62.6 | missed |  |
| Single agent | B07 | F078 | medanta | FY27Q1 | occupied_beds | 1902 | missed |  |
| Single agent | B07 | F113 | medanta | FY26Q4 | beds | 2950 | missed |  |
| Single agent | B07 | F114 | medanta | FY26Q4 | occupancy | 60.9 | missed |  |
| Single agent | B07 | F116 | medanta | FY26Q4 | occupied_beds | 1795 | missed |  |
| Single agent | B08 | F109 | ultratech | FY26Q2 | volume | 31.58 | right value, not accepted | unconfirmed |
| Single agent | B08 | F112 | ultratech | FY27Q2 | price | 5176 | right value, not accepted | superseded |
| Single agent | S1-3 | F029 | nuvoco | FY27Q1 | none | None | one-off where there is none |  |
| Single agent | S1-3 | F001 | dalmia | FY27Q1 | one_off | 177 | missed |  |
| Single agent | S1-3 | F002 | dalmia | FY27Q1 | one_off | 5 | missed |  |
| Single agent | S1-3 | F003 | dalmia | FY27Q2 | one_off | 282 | missed |  |
| Single agent | S1-3 | F004 | dalmia | FY27Q2 | one_off | 57 | missed |  |
| Single agent | S1-5 | F001 | dalmia | FY27Q1 | one_off | 177 | total instead of items | verified |
| Single agent | S1-5 | F002 | dalmia | FY27Q1 | one_off | 5 | total instead of items | verified |
| Single agent | S1-5 | F003 | dalmia | FY27Q2 | one_off | 282 | total instead of items | verified |
| Single agent | S1-5 | F004 | dalmia | FY27Q2 | one_off | 57 | total instead of items | verified |
| Single agent | S2-1 | F045 | eicher | FY26Q4 | volume | None | missed |  |
| Single agent | S2-1 | F046 | eicher | FY27Q1 | volume | 332940 | missed |  |
| Single agent | S2-3 | F045 | eicher | FY26Q4 | volume | None | missed |  |
| Single agent | S2-3 | F107 | tvsmotor | FY26Q4 | volume | 15.6 | missed |  |
| Single agent | S2-3 | F108 | tvsmotor | FY27Q1 | volume | 1.63 | missed |  |
| Single agent | S2-5 | F045 | eicher | FY26Q4 | volume | None | no answer for the company |  |
| Single agent | S2-5 | F046 | eicher | FY27Q1 | volume | 332940 | no answer for the company |  |
| Single agent | S2-5 | F067 | maruti | FY26Q4 | volume | 676209 | no answer for the company |  |
| Single agent | S2-5 | F068 | maruti | FY27Q1 | volume | 682724 | no answer for the company |  |
| Single agent | S2-5 | F107 | tvsmotor | FY26Q4 | volume | 15.6 | no answer for the company |  |
| Single agent | S2-5 | F108 | tvsmotor | FY27Q1 | volume | 1.63 | no answer for the company |  |
| Single agent | S3-1 | F018 | kims | FY26Q4 | one_off | 35 | right value, not accepted | unconfirmed |
| Single agent | S3-3 | F017 | kims | FY26Q4 | one_off | 74 | different value | verified |
| Single agent | S3-3 | F018 | kims | FY26Q4 | one_off | 35 | different value | verified |
| Single agent | S3-3 | F032 | rainbow | FY26Q4 | one_off | 129.5 | different value | verified |
| Single agent | S3-5 | F017 | kims | FY26Q4 | one_off | 74 | different value | verified |
| Single agent | S3-5 | F018 | kims | FY26Q4 | one_off | 35 | different value | verified |
| Single agent | S3-5 | F032 | rainbow | FY26Q4 | one_off | 129.5 | wrong company | verified |
| Single agent | S3-5 | F027 | medanta | FY26Q4 | none | None | one-off where there is none |  |
| Single agent | S3-5 | F117 | fortis | FY26Q4 | one_off | -9 | different value | verified |
| Single agent | S4-1 | F059 | kims | FY27Q1 | beds | 5639 | missed |  |
| Single agent | S4-1 | F060 | kims | FY27Q1 | occupancy | 49.0 | missed |  |
| Single agent | S4-1 | F063 | kims | FY27Q2 | beds | 5605 | missed |  |
| Single agent | S4-1 | F064 | kims | FY27Q2 | occupancy | 54.3 | missed |  |
| Single agent | S4-3 | F059 | kims | FY27Q1 | beds | 5639 | missed |  |
| Single agent | S4-3 | F060 | kims | FY27Q1 | occupancy | 49.0 | missed |  |
| Single agent | S4-3 | F061 | kims | FY27Q1 | price | 47200 | right value, not accepted | unconfirmed |
| Single agent | S4-3 | F062 | kims | FY27Q1 | occupied_beds | 2761 | right value, not accepted | unconfirmed |
| Single agent | S4-3 | F063 | kims | FY27Q2 | beds | 5605 | missed |  |
| Single agent | S4-3 | F064 | kims | FY27Q2 | occupancy | 54.3 | missed |  |
| Single agent | S4-3 | F065 | kims | FY27Q2 | price | 48277 | right value, not accepted | unconfirmed |
| Single agent | S4-3 | F066 | kims | FY27Q2 | occupied_beds | 3045 | right value, not accepted | unconfirmed |
| Single agent | S4-5 | F059 | kims | FY27Q1 | beds | 5639 | different value | verified |
| Single agent | S4-5 | F063 | kims | FY27Q2 | beds | 5605 | different value | verified |
| Hybrid RAG | A01 | F038 | ultratech | FY27Q1 | one_off | 43.23 | total instead of items | verified |
| Hybrid RAG | A01 | F039 | ultratech | FY27Q1 | one_off | -29.98 | total instead of items | verified |
| Hybrid RAG | A02 | F011 | jkcement | FY26Q4 | one_off | None | missed |  |
| Hybrid RAG | A05 | F034 | tmpv | FY26Q4 | one_off | 77 | different value | verified |
| Hybrid RAG | A05 | F035 | tmpv | FY26Q4 | one_off | -188 | right value, not accepted | unconfirmed |
| Hybrid RAG | A05 | F036 | tmpv | FY26Q4 | one_off | 1 | unit or scale | verified |
| Hybrid RAG | A05 | F037 | tmpv | FY27Q1 | one_off | 32 | right value, not accepted | unconfirmed |
| Hybrid RAG | A06 | F009 | fortis | FY27Q2 | one_off | 298 | right value, not accepted | unconfirmed |
| Hybrid RAG | A08 | F016 | kims | FY26Q2 | one_off | 3 | right value, not accepted | unconfirmed |
| Hybrid RAG | A08 | F020 | kims | FY27Q2 | one_off | 132 | right value, not accepted | unconfirmed |
| Hybrid RAG | A08 | F021 | kims | FY27Q2 | one_off | 8 | missed |  |
| Hybrid RAG | B02 | F042 | dalmia | FY27Q1 | price | 5098 | right value, not accepted | unconfirmed |
| Hybrid RAG | B02 | F044 | dalmia | FY27Q2 | price | 5042 | right value, not accepted | unconfirmed |
| Hybrid RAG | B04 | F106 | tvsmotor | FY26Q3 | volume | 15.44 | missed |  |
| Hybrid RAG | B04 | F107 | tvsmotor | FY26Q4 | volume | 15.6 | missed |  |
| Hybrid RAG | B07 | F077 | medanta | FY27Q1 | price | 70244 | missed |  |
| Hybrid RAG | B07 | F078 | medanta | FY27Q1 | occupied_beds | 1902 | missed |  |
| Hybrid RAG | B07 | F115 | medanta | FY26Q4 | price | 66687 | missed |  |
| Hybrid RAG | B07 | F116 | medanta | FY26Q4 | occupied_beds | 1795 | missed |  |
| Hybrid RAG | B08 | F110 | ultratech | FY26Q2 | price | 5076 | different value | verified |
| Full-context | A02 | F011 | jkcement | FY26Q4 | one_off | None | missed |  |
| Full-context | A06 | F008 | fortis | FY27Q1 | one_off | 953 | right value, not accepted | unconfirmed |
| Full-context | A06 | F009 | fortis | FY27Q2 | one_off | 298 | right value, not accepted | unconfirmed |
| Full-context | A07 | F027 | medanta | FY26Q4 | none | None | one-off where there is none |  |
| Full-context | A08 | F016 | kims | FY26Q2 | one_off | 3 | right value, not accepted | unconfirmed |
| Full-context | A08 | F020 | kims | FY27Q2 | one_off | 132 | right value, not accepted | unconfirmed |
| Full-context | A08 | F021 | kims | FY27Q2 | one_off | 8 | right value, not accepted | unconfirmed |
| Full-context | B02 | F042 | dalmia | FY27Q1 | price | 5098 | right value, not accepted | unconfirmed |
| Full-context | B02 | F044 | dalmia | FY27Q2 | price | 5042 | right value, not accepted | unconfirmed |
| Full-context | B03 | F055 | jklakshmi | FY26Q4 | volume | 38.96 | right value, not accepted | unconfirmed |
| Full-context | B03 | F057 | jklakshmi | FY27Q1 | volume | 35.98 | right value, not accepted | unconfirmed |
| Full-context | B04 | F106 | tvsmotor | FY26Q3 | volume | 15.44 | right value, not accepted | unconfirmed |
| Full-context | B07 | F075 | medanta | FY27Q1 | beds | 3037 | right value, not accepted | unconfirmed |
| Full-context | B07 | F077 | medanta | FY27Q1 | price | 70244 | missed |  |
| Full-context | B07 | F078 | medanta | FY27Q1 | occupied_beds | 1902 | missed |  |
| Full-context | B07 | F113 | medanta | FY26Q4 | beds | 2950 | right value, not accepted | unconfirmed |
| Full-context | B07 | F115 | medanta | FY26Q4 | price | 66687 | missed |  |
| Full-context | B07 | F116 | medanta | FY26Q4 | occupied_beds | 1795 | missed |  |
| Full-context | B08 | F110 | ultratech | FY26Q2 | price | 5076 | missed |  |
| Full-context | B08 | F111 | ultratech | FY27Q2 | volume | 35.94 | right value, not accepted | unconfirmed |
| Full-context | B08 | F112 | ultratech | FY27Q2 | price | 5176 | different value | verified |
