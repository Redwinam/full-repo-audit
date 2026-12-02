import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path

from .schema import relative_path


def git(root, *args):
    try:
        proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                              env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
        return proc.stdout if proc.returncode == 0 else None
    except FileNotFoundError:
        return None


def snapshot(root, state_dir, extra_paths=()):
    root, state_dir = root.resolve(), state_dir.resolve()
    if not root.is_dir():
        raise ValueError("Audit root is not a directory")
    if root == state_dir or state_dir in root.parents:
        raise ValueError("State directory cannot equal or contain the audit root")
    top = git(root, "rev-parse", "--show-toplevel")
    if top and Path(os.fsdecode(top).strip()).resolve() != root:
        raise ValueError("Use the Git repository root, not a subdirectory")
    listed = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard") if top else None
    names = set()
    if listed is not None:
        names.update(os.fsdecode(p) for p in listed.split(b"\0") if p)
        method = "git tracked + non-ignored untracked; ignored files/submodules require reconciliation"
    else:
        method = "filesystem walk excluding .git and audit state; no Git history available"
        def walk_error(error):
            raise error
        for parent, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
            base = Path(parent)
            dirs[:] = [d for d in dirs if d != ".git" and base / d != state_dir]
            for d in list(dirs):
                if (base / d).is_symlink():
                    names.add((base / d).relative_to(root).as_posix())
                    dirs.remove(d)
            names.update((base / f).relative_to(root).as_posix() for f in files)
    for name in extra_paths:
        if not relative_path(name):
            raise ValueError("extra_paths must contain safe root-relative file paths")
        names.add(name)
    files = {}
    for name in sorted(names):
        path = root / name
        if path == state_dir or state_dir in path.parents:
            continue
        # Do not traverse a directory symlink outside the audit root.
        if any(p.is_symlink() for p in path.parents if p != root and root in p.parents):
            files[name] = "symlink-parent-boundary"
            continue
        try:
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                digest = "symlink:" + hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
            elif stat.S_ISREG(info.st_mode):
                h = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        h.update(chunk)
                digest = f"file:{stat.S_IMODE(info.st_mode):o}:{h.hexdigest()}"
            elif stat.S_ISDIR(info.st_mode):
                digest = "directory-boundary:review-as-separate-root"
            else:
                digest = "special-file:unread"
        except OSError as error:
            digest = "unreadable:" + type(error).__name__
        files[name] = digest
    head = git(root, "rev-parse", "--verify", "HEAD") if top else None
    encoded = json.dumps(files, sort_keys=True, ensure_ascii=True).encode()
    return {"head": os.fsdecode(head).strip() if head else None,
            "fingerprint": hashlib.sha256(encoded).hexdigest(), "files": files, "method": method}
