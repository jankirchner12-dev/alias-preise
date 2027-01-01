#!/usr/bin/env python3
"""Encrypt and decrypt result files with OpenSSL AES-256-CBC and PBKDF2.

Flags are pinned so GitHub's OpenSSL 3 and macOS /usr/bin/openssl (LibreSSL 3.3.6)
derive the same key:
  -aes-256-cbc -pbkdf2 -iter 10000 -md sha256 -salt
LibreSSL 3.3.6 accepts -pbkdf2 and -iter; its default digest is already SHA-256
and its default iteration count is 10000. The flags are still passed explicitly.
The passphrase is read from a file and never placed on the command line.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

ITERATIONS = 10000
CIPHER_ARGS = [
    "-aes-256-cbc",
    "-pbkdf2",
    "-iter",
    str(ITERATIONS),
    "-md",
    "sha256",
    "-salt",
]


def openssl_bin() -> str:
    return os.environ.get("ALIAS_OPENSSL", "openssl")


def _run(args: list[str]) -> None:
    proc = subprocess.run(args, capture_output=True, text=True)
    if proc.returncode != 0:
        # stderr can mention "bad decrypt" but must never include the passphrase,
        # because the passphrase is passed as file:... rather than as a value.
        err = (proc.stderr or proc.stdout or "openssl failed").strip().splitlines()
        raise RuntimeError(err[-1] if err else "openssl failed")


def encrypt_file(src: Path, dest: Path, key_file: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            openssl_bin(),
            "enc",
            "-e",
            *CIPHER_ARGS,
            "-in",
            str(src),
            "-out",
            str(dest),
            "-pass",
            f"file:{key_file}",
        ]
    )


def decrypt_file(src: Path, dest: Path, key_file: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            openssl_bin(),
            "enc",
            "-d",
            *CIPHER_ARGS,
            "-in",
            str(src),
            "-out",
            str(dest),
            "-pass",
            f"file:{key_file}",
        ]
    )


def write_key_file(directory: Path, passphrase: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "results_key"
    path.write_text(passphrase, encoding="utf-8")
    os.chmod(path, 0o600)
    return path
