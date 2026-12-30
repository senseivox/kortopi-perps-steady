#!/usr/bin/env python3
"""Entrypoint sandbox make.fun: salin PREDICTED.json ke /output/PREDICTED.json."""
import json
import os
import shutil


def find_source():
    """Cari PREDICTED.json: lokasi sandbox, cwd, lalu direktori skrip ini."""
    candidates = (
        "/bot/PREDICTED.json",
        "PREDICTED.json",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json"),
    )
    for candidate in candidates:
        # isfile (bukan exists): direktori bernama sama tidak boleh lolos
        # lalu gagal di tengah penyalinan.
        if os.path.isfile(candidate):
            return candidate
    return None


def main():
    src = find_source()
    if src is None:
        raise SystemExit("PREDICTED.json tidak ditemukan")
    # Validasi JSON sebelum menyalin agar bind yang rusak gagal keras di
    # sini, bukan diam-diam terkirim ke /output.
    with open(src, encoding="utf-8") as f:
        json.load(f)
    os.makedirs("/output", exist_ok=True)
    # Salin atomik lewat berkas sementara: pembaca /output tidak pernah
    # melihat PREDICTED.json yang baru tertulis separuh.
    tmp = "/output/.PREDICTED.json.tmp"
    shutil.copyfile(src, tmp)
    os.replace(tmp, "/output/PREDICTED.json")


if __name__ == "__main__":
    main()
