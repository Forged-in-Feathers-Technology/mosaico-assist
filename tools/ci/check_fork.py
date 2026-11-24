#!/usr/bin/env python3
"""Fork-discipline and pin check (FND-01).

Fails (exit 1, one `VIOLATION file: [rule] message` line each) when the fork has
drifted from the pins recorded in UPSTREAM.md:

  allowlist       a path changed since the esp-mosaico-claw pin is not on the allowlist
  local-edits     an upstream-owned path was changed or deleted but is not listed
                  under "Local edits to upstream-owned files" in UPSTREAM.md
  pin-table       the Pins table is missing, has a blank cell, a duplicate row or a
                  missing required component
  pin-commit      a pin is not a full SHA, or the esp-mosaico-claw commit is not in
                  this repository
  gitlink         a submodule gitlink in HEAD differs from its pin row
  patch-base      the IDF patch Base-commit header differs from the pin rows
  bsp-pin         a git dependency on esp-mosaico-bsp names a commit that is not the
                  pin row
  ignore-lock     .gitignore (or any exclude file) ignores dependencies.lock
  tracked-private a tracked path starts with .planning/ or .local/
  removed-path    a removed vendor-upload path is tracked again

Standard library only. Usage: check_fork.py [--base SHA] [--allowlist FILE]
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

UPSTREAM_MD = "UPSTREAM.md"
DEFAULT_ALLOWLIST = Path(__file__).with_name("fork_allowlist.txt")

PINS_HEADING = "Pins"
PINS_HEADER = ("component", "pin", "where enforced")
LOCAL_EDITS_HEADING = "Local edits to upstream-owned files"

PIN_COMPONENT = "esp-mosaico-claw"
REQUIRED_COMPONENTS = (
    "esp-mosaico-claw",
    "esp-claw",
    "esp-mosaico-utils",
    "esp-mosaico-bsp (modules)",
    "esp-mosaico-bsp (spi_nand_flash)",
    "esp-idf",
    "container",
    "spi2-sct-fix patch base",
    "esp_board_manager",
    "esp-sr",
)
# Rows whose pin is a git commit and must be a full 40-character SHA.
SHA_COMPONENTS = (
    "esp-mosaico-claw",
    "esp-claw",
    "esp-mosaico-utils",
    "esp-mosaico-bsp (modules)",
    "esp-mosaico-bsp (spi_nand_flash)",
    "esp-idf",
    "spi2-sct-fix patch base",
)
GITLINKS = {
    "third-party/esp-claw": "esp-claw",
    "third-party/esp-mosaico-utils": "esp-mosaico-utils",
}
PATCH_FILE = "tools/esp-idf-release-v6.2-spi2-sct-fix.patch"
BSP_FILES = {
    "components/mosaico_camera_service/idf_component.yml": "esp-mosaico-bsp (modules)",
    "components/mosaic_ui/idf_component.yml": "esp-mosaico-bsp (modules)",
    "boards/esp_mosaico/board_devices.yaml": "esp-mosaico-bsp (spi_nand_flash)",
}
PRIVATE_PREFIXES = (".planning/", ".local/")
REMOVED_PATHS = (".github/workflows/build.yml", "tools/upload_firmware.py")

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
BSP_GIT_RE = re.compile(
    r"git:\s*\S*esp-mosaico-bsp(?:\.git)?\s*\n\s*version:\s*([0-9A-Za-z]+)")
BASE_COMMIT_RE = re.compile(r"^Base-commit:\s*(\S+)\s*$", re.MULTILINE)


def violation(file, rule, message):
    return "%s: [%s] %s" % (file, rule, message)


# ---------------------------------------------------------------- allowlist

def load_allowlist(path):
    """Read allowlist entries; skip blanks and # comments; reject unsafe entries."""
    entries = []
    for number, raw in enumerate(Path(path).read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("/") or ".." in line.split("/") or " " in line:
            raise ValueError("%s:%d: unsafe allowlist entry %r" % (path, number, line))
        if "*" in line and not line.endswith("/"):
            raise ValueError(
                "%s:%d: * is only allowed in a directory prefix %r" % (path, number, line))
        entries.append(line)
    return entries


def _prefix_regex(entry):
    # components/ma_*/ -> components/ma_<one or more non-slash>/<anything>
    parts = [re.escape(piece) for piece in entry.split("*")]
    return re.compile("^" + "[^/]+".join(parts))


def path_allowed(path, allowlist):
    """True when path equals an exact entry or sits under a directory-prefix entry."""
    for entry in allowlist:
        if entry.endswith("/"):
            if _prefix_regex(entry).match(path):
                return True
        elif path == entry:
            return True
    return False


# ------------------------------------------------------------- UPSTREAM.md

def _table_rows(text, heading):
    """Rows (lists of stripped cells) of the first table under `## heading`.

    The header row and the separator row are included as rows[0] and skipped
    by callers via the header check.
    """
    in_section = False
    rows = []
    started = False
    for line in text.splitlines():
        if line.startswith("## "):
            if in_section:
                break
            in_section = line[3:].strip() == heading
            continue
        if not in_section:
            continue
        stripped = line.strip()
        if stripped.startswith("|"):
            started = True
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
                continue
            rows.append(cells)
        elif started:
            break
    return rows


def parse_pin_table(text):
    """Return (pins, errors). pins maps component -> pin. Row order is irrelevant."""
    rows = _table_rows(text, PINS_HEADING)
    errors = []
    pins = {}
    if not rows:
        return pins, ["no table under the '## %s' heading" % PINS_HEADING]
    header = tuple(c.lower() for c in rows[0])
    if header != PINS_HEADER:
        return pins, ["Pins table header must be '| %s |', found '| %s |'"
                      % (" | ".join(PINS_HEADER), " | ".join(rows[0]))]
    for cells in rows[1:]:
        if len(cells) != 3:
            errors.append("row %r has %d cells, expected 3" % (cells, len(cells)))
            continue
        component, pin, where = cells
        if not component:
            errors.append("row with a blank component cell: %r" % (cells,))
            continue
        blanks = [name for name, value in zip(PINS_HEADER, cells) if not value]
        if blanks:
            errors.append("row '%s' has a blank %s cell" % (component, ", ".join(blanks)))
        if component in pins:
            errors.append("duplicate row for component '%s'" % component)
            continue
        pins[component] = pin.strip("`")
    for component in REQUIRED_COMPONENTS:
        if component not in pins:
            errors.append("missing row for component '%s'" % component)
    for component in SHA_COMPONENTS:
        pin = pins.get(component)
        if pin and not SHA_RE.match(pin):
            errors.append("'%s' pin must be a full 40-character lowercase SHA, found '%s'"
                          % (component, pin))
    return pins, errors


def parse_local_edits(text):
    """Set of paths listed in the 'Local edits to upstream-owned files' table."""
    rows = _table_rows(text, LOCAL_EDITS_HEADING)
    return {cells[0].strip("`") for cells in rows[1:] if cells and cells[0]}


# --------------------------------------------------------------------- git

def git(root, *args):
    return subprocess.run(["git", "-C", str(root)] + list(args),
                          capture_output=True, text=True)


def commit_exists(root, sha):
    return git(root, "cat-file", "-e", "%s^{commit}" % sha).returncode == 0


def path_at(root, rev, path):
    return git(root, "cat-file", "-e", "%s:%s" % (rev, path)).returncode == 0


def gitlink_sha(root, path):
    out = git(root, "ls-tree", "HEAD", "--", path)
    if out.returncode != 0 or not out.stdout.strip():
        return None
    mode, kind, rest = out.stdout.split(None, 2)
    if mode != "160000":
        return None
    return rest.split()[0]


# ------------------------------------------------------------------ checks

def verify_pins(root, pins):
    """Compare the pin rows with the gitlinks, the patch header and the BSP deps.

    The esp-mosaico-claw commit itself is checked in main(), where the diff base is chosen.
    """
    found = []
    for path, component in GITLINKS.items():
        actual = gitlink_sha(root, path)
        if actual is None:
            found.append(violation(path, "gitlink", "no submodule gitlink in HEAD"))
        elif actual != pins.get(component):
            found.append(violation(
                path, "gitlink", "HEAD has %s, UPSTREAM.md row '%s' says %s"
                % (actual, component, pins.get(component))))

    patch = Path(root) / PATCH_FILE
    if not patch.is_file():
        found.append(violation(PATCH_FILE, "patch-base", "patch file is missing"))
    else:
        match = BASE_COMMIT_RE.search(patch.read_text(errors="replace"))
        if not match:
            found.append(violation(PATCH_FILE, "patch-base", "no Base-commit header"))
        else:
            for component in ("esp-idf", "spi2-sct-fix patch base"):
                if match.group(1) != pins.get(component):
                    found.append(violation(
                        PATCH_FILE, "patch-base",
                        "Base-commit %s, UPSTREAM.md row '%s' says %s"
                        % (match.group(1), component, pins.get(component))))

    for path, component in BSP_FILES.items():
        target = Path(root) / path
        if not target.is_file():
            found.append(violation(path, "bsp-pin", "file is missing; update BSP_FILES"))
            continue
        pin = pins.get(component, "")
        for version in BSP_GIT_RE.findall(target.read_text(errors="replace")):
            if len(version) < 7 or not pin.startswith(version.lower()):
                found.append(violation(
                    path, "bsp-pin", "esp-mosaico-bsp version %s, UPSTREAM.md row "
                    "'%s' says %s" % (version, component, pin)))
    return found


def check_diff(root, base, allowlist, local_edits):
    found = []
    out = git(root, "diff", "--name-only", "--no-renames", "-z", base, "HEAD")
    if out.returncode != 0:
        return [violation("git diff", "pin-commit", out.stderr.strip() or "git diff failed")]
    for path in sorted(p for p in out.stdout.split("\0") if p):
        if not path_allowed(path, allowlist):
            found.append(violation(path, "allowlist", "changed since the pin but not on "
                                   "tools/ci/fork_allowlist.txt"))
        elif path_at(root, base, path) and path not in local_edits:
            found.append(violation(path, "local-edits", "upstream-owned and changed, but "
                                   "not listed under '%s' in UPSTREAM.md" % LOCAL_EDITS_HEADING))
    return found


def check_tree(root):
    found = []
    ignored = git(root, "check-ignore", "-q", "dependencies.lock")
    if ignored.returncode == 0:
        found.append(violation("dependencies.lock", "ignore-lock",
                               "is ignored; remove it from .gitignore so the lock can be committed"))
    tracked = [p for p in git(root, "ls-files", "-z").stdout.split("\0") if p]
    for path in tracked:
        if path.startswith(PRIVATE_PREFIXES):
            found.append(violation(path, "tracked-private",
                                   "tracked path under .planning/ or .local/ (D-11)"))
        if path in REMOVED_PATHS:
            found.append(violation(path, "removed-path",
                                   "vendor firmware upload path is tracked again (T-01-07)"))
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description="Fork discipline and pin check")
    parser.add_argument("--base", help="commit to diff against (default: esp-mosaico-claw row)")
    parser.add_argument("--allowlist", default=str(DEFAULT_ALLOWLIST))
    args = parser.parse_args(argv)

    top = git(".", "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        print("VIOLATION .: [git] not inside a git repository")
        return 1
    root = Path(top.stdout.strip())

    md = root / UPSTREAM_MD
    if not md.is_file():
        print("VIOLATION " + violation(UPSTREAM_MD, "pin-table", "file is missing"))
        return 1
    text = md.read_text()

    found = []
    pins, errors = parse_pin_table(text)
    found += [violation(UPSTREAM_MD, "pin-table", e) for e in errors]
    found += check_tree(root)

    base = args.base or pins.get(PIN_COMPONENT, "")
    changed = None
    if not SHA_RE.match(base):
        found.append(violation(UPSTREAM_MD, "pin-commit",
                               "no usable esp-mosaico-claw pin to diff against"))
    elif not commit_exists(root, base):
        found.append(violation(UPSTREAM_MD, "pin-commit",
                               "diff base %s is not a commit in this repository; "
                               "run: git fetch upstream" % base))
    else:
        found += check_diff(root, base, load_allowlist(args.allowlist),
                            parse_local_edits(text))
        changed = len([p for p in git(root, "diff", "--name-only", "--no-renames",
                                      base, "HEAD").stdout.splitlines() if p])
    if pins:
        found += verify_pins(root, pins)

    if found:
        for line in found:
            print("VIOLATION " + line)
        print("check_fork: FAIL (%d violation%s)" % (len(found), "" if len(found) == 1 else "s"))
        return 1
    print("check_fork: OK (%d changed path%s since %s, %d pins)"
          % (changed, "" if changed == 1 else "s", base[:12], len(pins)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
