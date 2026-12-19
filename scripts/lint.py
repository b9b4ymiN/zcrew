"""zcrew lint - contract v2 check before a worker gets the contract.

``zcrew lint [FILE|-] [--run RUN|THREAD] [--json]``

Checks a worker contract the way the bridge does at agent-start
(``bridge_compat.lint_contract``; config ``contractLint``: ``block`` refuses the
run, ``warn`` only reports, ``off``):

- every v2 section is there: OBJECTIVE, PROMISE, TYPE, SCOPE, DO NOT,
  ACCEPTANCE CRITERIA, VERIFY (PROMISE may be ``none - <reason>``)
- every acceptance criterion names its proof after ``proof:`` (``test NAME``,
  a `backticked` command, ``gate CHECK``, or the value to read back)
- the evidence matches TYPE (a bug names a repro, a refactor pins its output,
  a feature names what must not change, ...)
- SCOPE has a `backticked` path and VERIFY a `backticked` command

A correction ("REVIEW RESULT: FAIL ...") only checks the round budget: with
``--run`` it counts the rounds already sent on that thread.

Exit 0 when the contract passes, 1 when it has errors, 2 on a usage error.
Read-only: it reads the file and, with ``--run``, the gate record.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping

_LIB_NAME = "_zcrew_bridge_compat"


def _compat() -> ModuleType:
    module = sys.modules.get(_LIB_NAME)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(_LIB_NAME, Path(__file__).resolve().parent / "bridge_compat.py")
    if spec is None or spec.loader is None:
        raise ImportError("cannot load bridge_compat.py next to lint.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _gate() -> ModuleType:
    name = "_zcrew_gate"
    module = sys.modules.get(name)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / "gate.py")
    if spec is None or spec.loader is None:
        raise ImportError("cannot load gate.py next to lint.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def render(report: Mapping[str, Any], source: str) -> str:
    out = [f"LINT  {source}  ({report['kind']})"]
    contract = report.get("contract") or {}
    for ac in contract.get("acceptance") or []:
        proof = ac["proof"] or "-"
        out.append(f"  AC {ac['n']} [{ac['kind']:<8}] {ac['text'][:70]}  -> {proof[:60]}")
    for err in report["errors"]:
        out.append(f"[FAIL] {err}")
    for warn in report["warnings"]:
        out.append(f"[WARN] {warn}")
    out.append("")
    out.append("LINT: PASS" if report["ok"] else "LINT: FAIL  -> do not send this contract")
    return "\n".join(out) + "\n"


def run(args: Any, *, env: Mapping[str, str] | None = None, out: Any = None, stdin: Any = None) -> int:
    env = os.environ if env is None else env
    out = sys.stdout if out is None else out
    stdin = sys.stdin if stdin is None else stdin
    compat = _compat()
    source = args.file or "-"
    try:
        text = stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8-sig")
    except OSError as exc:
        sys.stderr.write(f"zcrew: cannot read {source}: {exc}\n")
        return 2
    corrections = None
    if args.run:
        gate = _gate()
        try:
            _path, data = gate.resolve_record(env, args.run, os.getcwd())
        except gate.GateError as exc:
            sys.stderr.write(f"zcrew: {exc}\n")
            return 2
        corrections = max(0, int(data.get("rounds", 1)) - 1)
    report = compat.lint_contract(text, corrections_so_far=corrections)
    if args.json:
        out.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    else:
        out.write(render(report, source))
    return 0 if report["ok"] else 1
