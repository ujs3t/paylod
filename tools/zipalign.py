#!/usr/bin/env python3
"""
Minimal zipalign (Python): aligns uncompressed (STORED) entries so their
data starts at an absolute aligned file offset - all entries to 4 bytes,
native libs (.so) to 4096 (page size). Mirrors `zipalign -f -p 4`.

Usage: zipalign.py <in.apk> <out.apk>
"""
import struct
import sys
import zipfile


def compute_extra(abs_data_start_guess, align):
    """
    Given the offset where data would start WITHOUT extra bytes,
    return extra-field bytes so the final data offset % align == 0.
    extra field = 4 byte header + payload (>= 0), so min length is 4
    when padding is needed at all.
    """
    pad = (align - (abs_data_start_guess % align)) % align
    if pad == 0:
        return b""
    if pad < 4:
        pad += align  # extra-field header itself needs 4 bytes
    # extra field id 0x0000 (padding), size = pad - 4
    return struct.pack("<HH", 0x0000, pad - 4) + b"\x00" * (pad - 4)


def align_zip(src, dst):
    aligned = 0
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            new = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            new.external_attr = info.external_attr
            new.comment = info.comment
            if info.compress_type == zipfile.ZIP_STORED:
                align = 4096 if info.filename.endswith(".so") else 4
                name_len = len(info.filename.encode("utf-8"))
                # absolute offset where data would start with NO extra bytes
                guess = zout.fp.tell() + 30 + name_len
                new.extra = compute_extra(guess, align)
                new.compress_type = zipfile.ZIP_STORED
                zout.writestr(new, data)
                data_off = zout.fp.tell() - len(data)
                if data_off % align != 0:
                    raise RuntimeError(
                        "alignment failed for %s: offset %d %% %d != 0"
                        % (info.filename, data_off, align))
                aligned += 1
            else:
                new.extra = b""
                new.compress_type = info.compress_type
                zout.writestr(new, data)
    return aligned


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    n = align_zip(sys.argv[1], sys.argv[2])
    print("zipalign: %d stored entries aligned -> %s" % (n, sys.argv[2]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
