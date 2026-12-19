"""zcrew contract - what the commander sent a worker, round by round.

``zcrew contract [RUN|THREAD] [--round N] [--json]``

Reads the gate record the bridge wrote at agent-start
(``~/.zcode-commander/gate/<runId>.json``): every round's prompt as the
commander wrote it (R1 = the contract, R2+ = the corrections, kept since
contract v2 in ``prompts``), the parsed contract (OBJECTIVE, PROMISE, TYPE,
SCOPE, DO NOT, acceptance criteria with their proof, VERIFY) and each
criterion's verdict from the last ``zcrew gate`` run. The zcrew mod's contract
viewer draws the ``--json`` output.

Read-only: it never runs the gate and never writes the record.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping


def _sibling(name: str, alias: str) -> ModuleType:
    module = sys.modules.get(alias)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(alias, Path(__file__).resolve().parent / f"{name}.py")
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {name}.py next to contract_view.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _compat() -> ModuleType:
    return _sibling("bridge_compat", "_zcrew_bridge_compat")


def _gate() -> ModuleType:
    return _sibling("gate", "_zcrew_gate")


def rounds_of(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every round's prompt. Records written before contract v2 kept no prompt text:
    their rounds are listed with ``text`` None (a Codex record still has its contract)."""
    prompts = [p for p in data.get("prompts") or [] if isinstance(p, dict)]
    if prompts:
        return [{"round": int(p.get("round") or i + 1), "runId": p.get("runId"), "at": p.get("at"),
                 "kind": p.get("kind") or ("correction" if i else "contract"),
                 "text": p.get("text"), "truncated": bool(p.get("truncated"))}
                for i, p in enumerate(prompts)]
    runs = list(data.get("runIds") or [])
    codex = data.get("codex") if isinstance(data.get("codex"), dict) else {}
    out = []
    for i in range(max(1, int(data.get("rounds", 1)))):
        text = codex.get("contractText") if i == 0 and isinstance(codex.get("contractText"), str) else None
        out.append({"round": i + 1, "runId": runs[i] if i < len(runs) else None,
                    "at": data.get("startedAt") if i == 0 else None,
                    "kind": "correction" if i else "contract", "text": text, "truncated": False})
    return out


def view(data: Mapping[str, Any]) -> dict[str, Any]:
    """The record as the contract viewer needs it."""
    compat = _compat()
    contract = dict(data.get("contract") or {})
    sections = contract.get("sections") or {}
    criteria = contract.get("acceptance")
    if not isinstance(criteria, list):  # a record from before contract v2
        criteria = compat.parse_acceptance(list(sections.get("ACCEPTANCE CRITERIA") or []))
    last = data.get("lastGate") if isinstance(data.get("lastGate"), dict) else None
    verdicts = {ac.get("n"): ac for ac in (last or {}).get("acceptance") or [] if isinstance(ac, dict)}
    acceptance = []
    for ac in criteria:
        seen = verdicts.get(ac.get("n")) or {}
        acceptance.append({"n": ac.get("n"), "text": ac.get("text", ""), "proof": ac.get("proof", ""),
                           "kind": ac.get("kind"), "status": seen.get("status"), "detail": seen.get("detail")})
    objective = " ".join((sections.get("OBJECTIVE") or [""])[:1])
    return {
        "run": (data.get("runIds") or [None])[-1], "runIds": list(data.get("runIds") or []),
        "thread": data.get("threadId"), "worker": data.get("worker") or "zcode", "cwd": data.get("cwd"),
        "title": objective, "version": int(contract.get("version") or (2 if sections.get("PROMISE") else 1)),
        "objective": list(sections.get("OBJECTIVE") or []), "promise": list(sections.get("PROMISE") or []),
        "type": contract.get("type"), "scope": list(sections.get("SCOPE") or []),
        "do_not": list(sections.get("DO NOT") or []), "verify": list(sections.get("VERIFY") or []),
        "acceptance": acceptance, "rounds": rounds_of(data),
        "lastGate": {k: last.get(k) for k in ("at", "round", "run", "mechanical", "verdict", "dod")} if last else None,
        "verdicts": list(data.get("verdicts") or []),
    }


MARK = {"PASS": "✓", "FAIL": "✗", "INCONCLUSIVE": "○", "JUDGMENT": "◇", None: "·"}


def render(v: Mapping[str, Any], round_number: int | None) -> str:
    rounds = v["rounds"]
    pick = next((r for r in rounds if r["round"] == round_number), rounds[-1] if rounds else None)
    tabs = " ".join(f"[R{r['round']}]" if r is not pick else f"[R{r['round']}]*" for r in rounds)
    out = [f"CONTRACT // {v['run']}   {tabs}", ""]
    out.append("OBJECTIVE   " + (" ".join(v["objective"]) or "-"))
    out.append("PROMISE     " + ("; ".join(v["promise"]) or "-  (v1 contract: none named)"))
    out.append("TYPE        " + (v["type"] or "-"))
    for label, key in (("SCOPE", "scope"), ("DO NOT", "do_not"), ("VERIFY", "verify")):
        for i, item in enumerate(v[key] or ["-"]):
            out.append(f"{label if i == 0 else '':<12}{item}")
    out.append("")
    dod = (v.get("lastGate") or {}).get("dod") or {}
    head = f"DoD (ACCEPTANCE -> PROOF)  {dod.get('passed', 0)}/{dod.get('total', len(v['acceptance']))}" if dod \
        else "DoD (ACCEPTANCE -> PROOF)  not gated yet"
    out.append(head)
    for ac in v["acceptance"]:
        out.append(f"  {MARK.get(ac['status'], '·')} {ac['n']}. {ac['text']}")
        out.append(f"       proof: {ac['proof'] or '-'}" + (f"  [{ac['status']}: {ac['detail']}]" if ac["status"] else ""))
    if pick is not None:
        out += ["", f"R{pick['round']} · {pick['kind']}" + (f" · {pick['runId']}" if pick.get("runId") else "")]
        if pick["text"] is None:
            out.append("  (not kept: this run started before zcrew kept every round's prompt)")
        else:
            out += ["  " + line for line in pick["text"].splitlines()]
            if pick.get("truncated"):
                out.append("  … (cut: longer prompts are kept to %d characters)" % _compat().PROMPT_MAX_CHARS)
    return "\n".join(out) + "\n"


def run(args: Any, *, env: Mapping[str, str] | None = None, out: Any = None) -> int:
    env = os.environ if env is None else env
    out = sys.stdout if out is None else out
    gate = _gate()
    try:
        _path, data = gate.resolve_record(env, args.ident, os.getcwd())
    except gate.GateError as exc:
        sys.stderr.write(f"zcrew: {exc}\n")
        return 2
    v = view(data)
    if args.json:
        # read through pipes with legacy code pages (the mod, Windows): keep it pure ASCII
        out.write(json.dumps(v, ensure_ascii=True) + "\n")
    else:
        out.write(render(v, args.round))
    return 0
