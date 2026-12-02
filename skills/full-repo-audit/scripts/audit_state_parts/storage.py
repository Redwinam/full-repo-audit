import fcntl
import json
import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .inventory import snapshot
from .schema import CHECKS, new_quality_review, resolve_output_language, unit


def atomic_text(path, value):
    fd, name = tempfile.mkstemp(prefix=".audit-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def atomic_json(path, value):
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def upgrade_quality(state):
    """Preserve prior work; classification and quality conclusions require a reviewer."""
    ledger = json.loads((state / "ledger.json").read_text(encoding="utf-8"))
    findings = json.loads((state / "findings.json").read_text(encoding="utf-8"))
    if ledger.get("quality_contract_version") == 1:
        return {"status": "unchanged", "quality_contract_version": 1}
    if ledger.get("schema_version") != 1 or findings.get("schema_version") != 1:
        raise ValueError("Only schema_version 1 audit state can be upgraded")
    if ledger.get("quality_contract_version") is not None:
        raise ValueError("Unsupported quality contract; do not downgrade it")
    # Backup before any mutation. Keep the original bytes, IDs, source snapshot and evidence.
    backup = Path(tempfile.mkdtemp(prefix="pre-quality-upgrade-", dir=state))
    names = [name for name in ("ledger.json", "findings.json", "coverage.json", "resume.md")
             if (state / name).is_file()]
    for name in names:
        shutil.copyfile(state / name, backup / name)
    ledger["quality_contract_version"] = 1
    ledger["quality_review"] = new_quality_review()
    for finding in findings["findings"]:
        finding.setdefault("kind", "unclassified")
        finding.setdefault("quality_dimensions", [])
    try:
        atomic_json(state / "findings.json", findings)
        atomic_json(state / "ledger.json", ledger)
        atomic_json(state / "coverage.json", {"status": "in_progress", "quality_contract_version": 1,
                    "errors": ["Quality dimensions and existing finding classification need review after upgrade"]})
    except OSError:
        for name in names:
            atomic_text(state / name, (backup / name).read_text(encoding="utf-8"))
        if "coverage.json" not in names and (state / "coverage.json").exists():
            (state / "coverage.json").unlink()
        raise
    return {"status": "in_progress", "quality_contract_version": 1, "backup": str(backup),
            "next_action": "Classify existing findings and review quality dimensions; retain valid source reviews"}


def initialize(args):
    root, state = args.root.resolve(), args.state_dir.resolve()
    if state.exists() and any(state.iterdir()):
        raise ValueError("State directory is not empty; resume it or choose a new audit ID")
    policy, resolved = resolve_output_language(args.output_language, getattr(args, "resolved_output_language", None))
    snap = snapshot(root, state)
    ledger = {"schema_version": 1, "audit_id": state.name, "root": str(root),
              "config": {"output_language": policy, "resolved_output_language": resolved, "mode": getattr(args, "mode", "report-only"),
                         "runtime_audit": args.runtime, "batch_target_units": 15},
              "extra_paths": [], "snapshot": snap,
              "quality_contract_version": 1, "quality_review": new_quality_review(),
              "surfaces": {s: {"status": "pending", "evidence": []} for s in CHECKS},
              "units": [unit("file", p, [p]) for p in snap["files"]]}
    state.mkdir(parents=True, exist_ok=True)
    (state / "batches").mkdir()
    atomic_json(state / "ledger.json", ledger)
    atomic_json(state / "findings.json", {"schema_version": 1, "findings": []})
    (state / "resume.md").write_text(
        "# 审查续审位置\n\n状态：in_progress\n\n已建立文件清单；尚未进行语义 inventory 或审查。下一步：核对各审查面注册入口，补齐 units 与 discovery 证据。\n"
        if resolved == "zh-CN" else
        "# Resume\n\nStatus: in_progress. File manifest seeded; semantic discovery and review have not started. Reconcile registries and add semantic units next.\n",
        encoding="utf-8")
    return {"state_dir": str(state), "files": len(snap["files"]), "mode": getattr(args, "mode", "report-only"), "status": "in_progress"}


@contextmanager
def state_lock(state):
    """Serialize CLI transactions on the stable directory inode."""
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)
