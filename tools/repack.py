#!/usr/bin/env python3
"""
Repack an APK: copy everything from the original, replace/add given dex
files, and strip the old (now invalid) v1 signature files.

Usage: repack.py <original.apk> <out.apk> <arcname>=<path> [<arcname>=<path> ...]
"""
import sys
import zipfile


def is_old_signature(name):
    if not name.startswith("META-INF/"):
        return False
    upper = name.upper()
    return (
        upper.endswith(".SF")
        or upper.endswith(".RSA")
        or upper.endswith(".DSA")
        or upper.endswith(".EC")
        or upper.endswith("MANIFEST.MF")
    )


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    orig, out = sys.argv[1], sys.argv[2]
    repl = {}
    for arg in sys.argv[3:]:
        name, path = arg.split("=", 1)
        repl[name] = path

    copied = replaced = dropped = 0
    with zipfile.ZipFile(orig) as zin, zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            name = info.filename
            if is_old_signature(name):
                dropped += 1
                continue
            if name in repl:
                with open(repl.pop(name), "rb") as f:
                    data = f.read()
                new = zipfile.ZipInfo(name, date_time=info.date_time)
                new.compress_type = zipfile.ZIP_DEFLATED
                new.external_attr = info.external_attr
                zout.writestr(new, data)
                replaced += 1
                continue
            data = zin.read(name)
            new = zipfile.ZipInfo(name, date_time=info.date_time)
            new.compress_type = info.compress_type
            new.external_attr = info.external_attr
            new.extra = b""
            new.flag_bits = 0
            zout.writestr(new, data)
            copied += 1

        # brand-new entries (e.g. classes4.dex)
        for name, path in repl.items():
            with open(path, "rb") as f:
                data = f.read()
            new = zipfile.ZipInfo(name)
            new.compress_type = zipfile.ZIP_DEFLATED
            new.external_attr = 0o644 << 16
            zout.writestr(new, data)
            replaced += 1

    print("repack: %d copied, %d replaced/added, %d old-signature dropped -> %s"
          % (copied, replaced, dropped, out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
