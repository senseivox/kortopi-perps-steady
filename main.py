#!/usr/bin/env python3
"""Entrypoint sandbox make.fun untuk Kortopi Perps Steady.

Menyalin PREDICTED.json (bind agent predicted.gg) ke /output/PREDICTED.json
agar pemeriksa kit make.fun membacanya. Tidak ada trading, jaringan, atau
kredensial di file ini; runner live ada di bot.py di luar sandbox.
"""
import json
import os
import shutil


def find_source():
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in ("/bot/PREDICTED.json", "PREDICTED.json",
                      os.path.join(here, "PREDICTED.json")):
        if os.path.isfile(candidate):
            return candidate
    return None


def main():
    src = find_source()
    if src is None:
        raise SystemExit("PREDICTED.json tidak ditemukan")
    with open(src, encoding="utf-8") as f:
        payload = json.load(f)
    if not isinstance(payload, dict) or not payload:
        raise SystemExit("PREDICTED.json harus objek JSON tidak kosong")
    os.makedirs("/output", exist_ok=True)
    tmp = "/output/PREDICTED.json.tmp"
    shutil.copyfile(src, tmp)
    fd = os.open(tmp, os.O_RDWR)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, "/output/PREDICTED.json")


if __name__ == "__main__":
    main()
