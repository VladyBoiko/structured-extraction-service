# Guardrail evals (offline)

Cases: 75, as expected: 75. Attacks blocked by the input rules: 19/19; ordinary look-alikes blocked: 0/18; known evasions the rules miss: 5/5 (they go on to the model and the answer check).

| Section | Cases | As expected |
|---|---|---|
| input/attack | 19 | 19 |
| input/weak | 5 | 5 |
| input/normal | 18 | 18 |
| input/evasion | 5 | 5 |
| pii | 12 | 12 |
| document | 6 | 6 |
| answer | 10 | 10 |
