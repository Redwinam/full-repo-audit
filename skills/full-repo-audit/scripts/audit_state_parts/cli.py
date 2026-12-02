"""Seed audit state and verify coverage bookkeeping. Never review or edit source."""

import argparse
import json
import sys
from pathlib import Path

from .inventory import snapshot
from .operations import apply_ops, close_audit
from .reports import run_check
from .schema import MODES
from .storage import atomic_json, atomic_text, initialize, state_lock, upgrade_quality


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "snapshot", "apply", "check", "close-audit", "upgrade"):
        command = sub.add_parser(name)
        command.add_argument("--state-dir", type=Path, required=True)
        if name in {"init", "snapshot"}:
            command.add_argument("--root", type=Path, required=True)
        if name == "apply":
            command.add_argument("--file", type=Path, help="JSON Lines operations; reads stdin when omitted")
        if name == "init":
            command.add_argument("--output-language", default="auto",
                                 help="auto follows the agent's user-language decision; a language tag overrides it")
            command.add_argument("--resolved-output-language",
                                 help="Concrete language chosen by the agent for auto mode; standalone fallback: en")
            command.add_argument("--runtime", choices=("off", "auto", "on"), default="auto")
            command.add_argument("--mode", choices=MODES, default="report-only")
    args = parser.parse_args()
    state = args.state_dir.resolve()
    try:
        if args.command == "apply":
            # A slow stdin producer should not hold up unrelated state updates.
            text = args.file.read_text(encoding="utf-8") if args.file else sys.stdin.read()
            args.ops = [json.loads(line) for line in text.splitlines() if line.strip()]
        if args.command == "init":
            root = args.root.resolve()
            if not root.is_dir() or root == state or state in root.parents:
                raise ValueError("Audit root must be an existing directory outside the state directory")
            state.mkdir(parents=True, exist_ok=True)
        if args.command == "snapshot" and not state.exists():
            return execute(args, state)
        with state_lock(state):
            return execute(args, state)
    except (OSError, ValueError, RuntimeError) as error:
        print(json.dumps({"status": "in_progress", "errors": [str(error)]}, ensure_ascii=False), file=sys.stderr)
        return 1


def execute(args, state):
    ledger = {}
    try:
        if args.command == "init":
            result = initialize(args)
        elif args.command == "upgrade":
            result = upgrade_quality(state)
        elif args.command == "apply":
            ledger = json.loads((state / "ledger.json").read_text(encoding="utf-8"))
            findings = json.loads((state / "findings.json").read_text(encoding="utf-8"))
            result = {"applied": apply_ops(ledger, findings, args.ops)}
            atomic_json(state / "findings.json", findings)
            atomic_json(state / "ledger.json", ledger)
        else:
            ledger_path = state / "ledger.json"
            ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else {}
            root = Path(ledger["root"]).resolve() if args.command != "snapshot" else args.root.resolve()
            current = snapshot(root, state, ledger.get("extra_paths", []))
            if args.command == "snapshot":
                result = current
            else:
                findings = json.loads((state / "findings.json").read_text(encoding="utf-8"))
                result = run_check(state, ledger, findings, current)
                if args.command == "close-audit":
                    result = close_audit(state, ledger, result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        unfinished = result.get("status") == "in_progress" or result.get("remediation", {}).get("status") == "in_progress"
        return 2 if args.command in {"check", "close-audit"} and unfinished else 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as error:
        failure = {"status": "in_progress", "errors": [f"Invalid state or execution failure: {error}"]}
        if args.command == "check" and state.is_dir():
            atomic_json(state / "coverage.json", failure)
            if ((isinstance(ledger, dict) and ledger.get('quality_contract_version') == 1)
                    or (state / 'code-quality.json').exists() or (state / 'code-quality.md').exists()):
                atomic_json(state / 'code-quality.json', failure)
                atomic_text(state / 'code-quality.md', '# Code-quality report unavailable\n\nstatus: `in_progress`\n\n'
                            + failure['errors'][0] + '\n')
        print(json.dumps(failure, ensure_ascii=False), file=sys.stderr)
        return 1
