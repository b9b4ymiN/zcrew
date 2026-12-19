# Example worker contract (v2)

Contract v2 closes work from what was promised, not from what was done: every
contract names the promise it serves and its change type, and every acceptance
criterion names the proof that settles it. `zcrew lint contract.md` checks this;
the bridge runs the same check at `agent-start` (config `contractLint`: `block`
refuses the run, `warn` only reports, `off`).

```text
OBJECTIVE
Show current and proposed scenarios side by side in Plan Inspector.

PROMISE
- P-012 a planner can compare the proposed scenario with the current one before applying it

TYPE: feature

CONTEXT
- The planner already exposes current/proposed scenario data through `useScenario`.
- Keep business rules outside React presentation components.

SCOPE
- `components/PlanInspector/**`
- `hooks/useScenario.ts`

DO NOT
- change `api/**` (the API contract) or `db/schema/**`
- add a UI framework or any package to `package.json`

ACCEPTANCE CRITERIA
1. Current and proposed columns are labelled and distinguishable - proof: test PlanInspector.test_scenario_labels
2. PDD delta and capacity violations are visible - proof: test PlanInspector.test_violation_badges
3. With no proposed scenario the inspector is unchanged - proof: test PlanInspector.test_no_proposal_unchanged
4. No test removed or skipped - proof: gate tests
5. Type check passes - proof: `npm run typecheck`

VERIFY
- `npm test -- PlanInspector --verbose`
- `npm run typecheck`

REPORT
Changed files, the commands you ran with their result lines, and anything you could
not prove. Do not self-approve.
```

## The rules

1. **PROMISE** in every contract: the promise ids or user-visible outcome it serves, or
   `none - <reason>` (an internal chore).
2. **Every acceptance criterion can pass or fail and names its proof** after `proof:`:
   - `test NAME` — a test that must exist in the code and pass in VERIFY's output
     (run the suite verbosely so the output names each test);
   - a `` `command` `` — `zcrew gate` runs it;
   - `gate CHECK` — the gate's own `scope`, `do-not`, `tests` or `verify` result;
   - anything else (a value to read back, a screenshot) — the reviewer judges it.
3. **The evidence matches TYPE** (`feature`, `bug`, `refactor`, `perf`, `storage`,
   `docs`, `config`, `test`, `chore`): a bug names a repro that fails before the fix, a
   refactor pins its output and proves it identical, a feature names what must not
   change, perf gives before/after numbers, storage reads the value back.
4. **A check that cannot run is INCONCLUSIVE, never PASS.** `zcrew gate` gives each
   criterion PASS / FAIL / INCONCLUSIVE / JUDGMENT; accepting with an INCONCLUSIVE one
   needs `--override "reason"`.
5. **A changed approach that no longer meets the promise is reported, never silent**:
   the worker stops and says "this will not fully meet P-xxx".
6. **At most 2 correction rounds per thread.** The third is refused; start a new thread
   with a full contract that includes what you learned.

`zcrew contract RUN` shows what was sent to the worker, round by round (R1 the contract,
R2+ the corrections), with each criterion's verdict from the last gate; the zcrew mod
shows the same in its contract viewer (`[คำสั่ง]` / `[orders]` on a run).
