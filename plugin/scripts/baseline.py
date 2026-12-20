"""Project fingerprint from codex-orchestrator review_check.py. Detection only."""
import hashlib, os, stat, subprocess
from pathlib import Path


def _git(root, *args):
    return subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args],
                          capture_output=True, check=True, timeout=60).stdout


def _entries(root, git):
    if git:
        if _git(root, "rev-parse", "--show-prefix").strip():
            raise ValueError("Run at the worktree root.")
        names = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        for raw in sorted(set(names.split(b"\0")) - {b""}):
            rel = Path(os.fsdecode(raw))
            if rel.anchor or ".." in rel.parts or ".git" in rel.parts:
                raise ValueError("Unsafe Git path")
            if ".handoff" in rel.parts:
                continue
            path = root / rel
            # Check each component before following it, including replaced tracked directories.
            part = root
            for component in rel.parts:
                part = part / component
                if not os.path.lexists(part):
                    break  # deleted entry
                _reject_link(part)
            else:
                if not path.is_file():
                    raise ValueError("Nested repository or unsupported file")
                yield path
    else:
        def visit(folder):
            for path in sorted(folder.iterdir()):
                if path.name == ".git":
                    raise ValueError("Select a single project. Found a nested Git repository.")
                if path.name == ".handoff":
                    continue
                _reject_link(path)
                if path.is_dir():
                    yield from visit(path)
                elif path.is_file():
                    yield path
                else:
                    raise ValueError("Unsupported project entry")
        yield from visit(root)


def _reject_link(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Cannot verify a link or junction in the snapshot: {path.name}")


def snapshot(root):
    if root == Path(root.anchor) or root == Path.home().resolve():
        raise ValueError("Select a bounded project directory.")
    git = any((folder / ".git").exists() for folder in (root, *root.parents))
    digest = hashlib.sha256()
    if git:
        digest.update(_git(root, "rev-parse", "HEAD"))
        digest.update(_git(root, "ls-files", "--stage", "-z"))
    for source in _entries(root, git):
        rel = source.relative_to(root)
        digest.update(os.fsencode(rel.as_posix()) + b"\0")
        digest.update(str(stat.S_IMODE(source.stat().st_mode)).encode() + b"\0")
        with source.open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()
