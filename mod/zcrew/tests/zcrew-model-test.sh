#!/usr/bin/env sh
# Run the mod's pure-logic tests (model.test.ts) with bun, outside Claude Code.
# `claude-code/testing` only exists inside Claude Code, so this writes a small stand-in
# under ./node_modules (git-ignored) that maps describe/test/expect onto bun:test.
# hooks.test.ts needs the real engine: run `claude plugin test mod/zcrew` for it.
set -eu
root=$(cd "$(dirname "$0")/../../.." && pwd)
shim="$root/node_modules/claude-code"
mkdir -p "$shim"
cat > "$shim/package.json" <<'JSON'
{ "name": "claude-code", "version": "0.0.0-zcrew-test-stand-in", "type": "module", "exports": { ".": "./index.ts", "./testing": "./testing.ts" } }
JSON
printf '%s\n' "export { describe, expect, test } from 'bun:test'" "export const mock = {}" > "$shim/testing.ts"
printf '%s\n' "export const atom = (..._a: unknown[]) => ({})" "export const read = async () => ({})" "export const update = async () => {}" > "$shim/index.ts"
cd "$root"
exec bun test mod/zcrew/tests/model.test.ts
