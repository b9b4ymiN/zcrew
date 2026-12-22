## What changes for the user

Before:

After:

## How

## Definition of done

- [ ] `python -m unittest discover -s tests` passes on Windows and Ubuntu (zcrew-ci is green)
- [ ] No test was deleted, weakened or skipped to get green
- [ ] Mod changes: `sh mod/zcrew/tests/zcrew-model-test.sh` passes, and `claude plugin validate mod/zcrew && claude plugin test mod/zcrew` was run on Windows (paste the result lines)
- [ ] A reviewer who did not write the change checked the diff against this list
- [ ] CHANGELOG.md has the change under "Unreleased"
- [ ] Anything on the "Never change without asking" list in CLAUDE.md was approved by the owner (name it here)
