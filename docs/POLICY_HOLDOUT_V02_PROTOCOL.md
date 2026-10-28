# Policy holdout v0.2 — integrated preregistration

This protocol and `POLICY_HOLDOUT_V02_PREREG.json` must be committed together
with all referenced source and configuration **before any holdout generation,
reading, overlap check, or evaluation**. The operator supplies the full commit
ID to the runner; it requires HEAD, committed preregistration bytes, all frozen
source bytes, the fixed input configuration, prior CNF inventory, and the
verified original train winner to agree before the local split is reserved.
This is a procedural, content-addressed freeze, not a cryptographic signature or
independent timestamp. After reservation, even an empty or interrupted directory
marks the split consumed; do not delete it, retry it, or tune on any exposed data.

The frozen winner is the original train-selected `component`, with unchanged
weights, versus `combined` control. No tuning or candidate selection occurs.
Exactly 30 seeds 30001–30030 in each of four families, n=12, ratio=4, five
repeats and both policies yield 120 instances and 1,200 runs. One spawned CPU
worker at a time, no warmup; order rotates by instance and repeat. Solver node
limit 25, solver time 0.5 s, hard parent deadline 2.5 s, cache 10,000. Every
formula is checked against all retained prior DIMACS bytes and against all other
holdout bytes, after reservation; any overlap consumes the split and aborts.
This is exact byte matching, not detection of logically equivalent formulas.
Truth-table counts independently check each exact result; a mismatch or worker
error is recorded and immediately stops the campaign. Timeouts and node limits
are unknown, never zero. Raw JSONL and CSV are flushed and fsynced per result;
partial/interrupted output is not a completed campaign. Results and formulas
are preserved create-only; verification recomputes oracle counts on saved inputs.

Analyze each family separately, with each seed/instance as the resampling unit:
mean paired solved fraction difference, 2,000 percentile bootstrap replicates,
seed 91309, and regressions. Report exact/unknown/error and reasons, nodes,
wall time and RSS availability. Conditional timing ratios use only instances
where both arms solve all five repeats, comparing their mean solver seconds;
report sample count, median control/candidate ratio, percentile instance-level
bootstrap and regressions. Timing is exploratory and conditional, not a
success-only unconditional speed claim. RSS is Linux worker ru_maxrss with an
inherited/startup floor, not reliable comparative memory evidence. Any result
is synthetic and does not satisfy the mature-baseline performance gate.

Run only after checking the committed preregistration and independent review:

```
commit=$(git rev-parse HEAD)
python3 -m sat_frontier.policy_holdout --prereg-commit "$commit"
python3 verify_policy_holdout.py
```

The create-only reservation is durable on the local filesystem after directory
fsync; it is not a security boundary. Other clones, operators deleting files or
rewriting Git history, uncontrolled Python paths, direct solver calls, and the
existing generic campaign can bypass this workflow. Confirm other clones have
not used the split by coordination; no mechanism here can guarantee global
exclusivity or authenticate untrusted operators. Never assert global security.
