#!/usr/bin/env python3
"""Where the gitignored .local/ directory is, from any checkout or worktree.

Tokens, the flash dump gate and local builds live in <main checkout>/.local, which is
ignored by git and exists only in the main checkout. A linked worktree or a script run
from a subdirectory must find the same directory. MA_LOCAL_DIR overrides the location.

    python3 tools/common/local_paths.py     # prints the directory, creating it (mode 700)
"""
import os
import subprocess
import sys
from pathlib import Path

ENV_VAR = "MA_LOCAL_DIR"
DIR_MODE = 0o700


def main_checkout(start=None):
    """Root of the main checkout: the parent of the shared git directory.

    Inside a linked worktree `git rev-parse --git-common-dir` points at the main
    checkout's .git, so the answer is the same from every worktree.
    """
    here = Path(start) if start else Path(__file__).resolve().parent
    out = subprocess.run(
        ["git", "-C", str(here), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError("not inside a git checkout: %s" % out.stderr.strip())
    return Path(out.stdout.strip()).parent


def local_dir(start=None):
    """The local-only directory, created with mode 700 when it does not exist."""
    override = os.environ.get(ENV_VAR)
    if override:
        path = Path(override).expanduser()
        if not path.is_absolute():
            raise RuntimeError("%s must be an absolute path, got %r" % (ENV_VAR, override))
    else:
        path = main_checkout(start) / ".local"
    existed = path.is_dir()
    path.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    if not existed:
        os.chmod(path, DIR_MODE)  # mkdir mode is masked by the umask
    elif not override and path.stat().st_mode & 0o077:
        os.chmod(path, DIR_MODE)  # our own default directory: tighten, never loosen
    elif path.stat().st_mode & 0o077:
        print("warning: %s is accessible by group or others" % path, file=sys.stderr)
    return path


def main():
    try:
        print(local_dir())
    except RuntimeError as error:
        print("local_paths: %s" % error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
