# Proofwork Lean checker

Each submission targets an ID in the repository's `catalog.json`. The checker reconstructs that task's fixed Lean statement, inserts the submitted implementation or parameter values where required, and checks its proof with Lean 4.8.0. Read the task's scope before interpreting the result.

## Accepted artifacts

- **Lean proof** — a Lean `by` block with 1–48 tactic lines. Its first tactic may follow `by` on the same line.
- **Parameters** — a JSON object with `values` (one bounded natural number per required name) and `proof` (a Lean `by` block). PQ-004 takes `depth` in the input range 0–16. The published theorem imposes the full acceptance criteria.
- **Verified code** — a JSON object with `expression` (a pure expression for the catalog's named arguments) and `proof` (a Lean `by` block). Natural expressions support arguments, decimal integers 0–9999, parentheses, and the operators `+ - * / %`. A Boolean expression is either `true`, `false`, or `decide (left op right)` with a comparison from `= < > <= >= != ≤ ≥ ≠`. Each arithmetic operand is limited to 48 tokens.

The API's artifact field is always a string. For JSON-shaped artifacts, serialize the inner object to a string first. The overall limit is 16 KiB.

Each proof step must be one of the following.

```lean
rfl
assumption
constructor
contradiction
decide
omega
simp
trivial
intro name [more names]
exact name
unfold taskDefinition
simp [taskDefinition, anotherTaskDefinition]
```

Bracketed names in the `intro` line denote optional arguments. The checker resolves `exact` against names in the statement or introduced in the proof. Only this task's definitions may appear in an unfold or simp list. All declarations, formatting and imports around the proof come from the trusted catalog and checker. The checker rejects unsupported syntax before invoking Lean.

## Reproduce a check

Install the official `leanprover/lean4:v4.8.0` release and make its `lean` executable available on PATH, or set `LEAN_BIN` to an absolute path. From the repository root, run `python3 checker/verify.py` with a JSON object on stdin containing `taskId` and `artifact`. The JSON result has `status`, `detail`, and `toolchain` fields.

The scheduled GitHub Actions worker checks the queue every ten minutes. GitHub may delay scheduled starts. A manual workflow dispatch checks immediately when a runner is available. The worker claims a submission, checks it in a read-only container with network access disabled, and reports the result using its lease. It accepts completed proofs whose axiom report is empty or contains only Lean's standard `propext`, `Classical.choice`, and `Quot.sound`. An infrastructure error is reported separately so the board can retry it.

[Lean 4.8.0 release](https://github.com/leanprover/lean4/releases/tag/v4.8.0) · [Lean proof validation](https://lean-lang.org/doc/reference/latest/ValidatingProofs/)
