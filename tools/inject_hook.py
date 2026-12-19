#!/usr/bin/env python3
"""
Injects the AdminClient.init(...) call into the onCreate method of target
smali classes inside a decoded APK tree (apktool output).

Usage: inject_hook.py <decoded_dir>
"""
import glob
import os
import re
import sys

# (smali file, onCreate signature regex)
TARGETS = [
    ("com/oclock/liquidglass/MainActivity.smali", r"onCreate\(Landroid/os/Bundle;\)V"),
    ("com/oclock/liquidglass/SystemOverlayService.smali", r"onCreate\(\)V"),
]

INVOKE = (
    "    invoke-static/range {p0 .. p0}, "
    "Lcom/oclock/liquidglass/admin/AdminClient;->init(Landroid/content/Context;)V"
)
MARKER = "Lcom/oclock/liquidglass/admin/AdminClient;->init"

# first real Dalvik instruction (not a directive '.', not a label ':')
INSTR_RE = re.compile(r"^\s+[a-z][a-z0-9/_-]*")


def find_smali(decoded, rel):
    hits = glob.glob(os.path.join(decoded, "smali*", rel))
    return hits[0] if hits else None


def inject(path, sig_re):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()

    # already injected?
    if any(MARKER in ln for ln in lines):
        return "already"

    # locate the target onCreate method
    start = None
    for i, ln in enumerate(lines):
        if re.match(r"^\s*\.method\b.*\b" + sig_re, ln):
            start = i
            break
    if start is None:
        return "NO onCreate found (%s)" % sig_re

    # find first instruction line after the method header (skip directives/labels)
    insert_at = None
    for i in range(start + 1, len(lines)):
        ln = lines[i]
        if ln.strip().startswith(".method"):
            break  # next method, shouldn't happen
        if INSTR_RE.match(ln) and not ln.strip().startswith("."):
            insert_at = i
            break
    if insert_at is None:
        return "no instruction found in onCreate"

    lines.insert(insert_at, INVOKE + "\n")
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    return "injected at line %d" % (insert_at + 1)


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    decoded = sys.argv[1]
    if not os.path.isdir(decoded):
        print("not a directory: %s" % decoded)
        return 2

    rc = 0
    for rel, sig in TARGETS:
        path = find_smali(decoded, rel)
        if not path:
            print("[!] not found (skipped): %s" % rel)
            continue
        status = inject(path, sig)
        print("[+] %s -> %s" % (rel, status))
        if status.startswith("NO ") or status.startswith("no "):
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
