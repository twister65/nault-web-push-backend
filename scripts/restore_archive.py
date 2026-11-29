#!/usr/bin/env python3
"""Extract only regular files/directories from the expected backup layout."""
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tarfile


def extract_backup(archive, target, service):
    archive, target = Path(archive), Path(target)
    if service not in ("nault-push", "nault-push-test"):
        raise ValueError("Invalid service")
    if not target.is_dir() or any(target.iterdir()):
        raise ValueError("Staging directory must be empty")
    prefixes = (
        f"etc/{service}",
        f"var/lib/{service}",
        f"opt/nault-web-push-backend/{service}/backend",
    )
    exact = {
        f"etc/systemd/system/{service}.service",
        f"opt/nault-web-push-backend/{service}/requirements.txt",
    }
    seen = set()
    with tarfile.open(archive, "r:gz") as tf:
        for member in tf:
            name = member.name
            path = PurePosixPath(name)
            if (path.is_absolute() or ".." in path.parts or str(path) != name
                    or name in seen or not (
                        name in exact or any(name == p or name.startswith(p + "/") for p in prefixes))
                    or not (member.isfile() or member.isdir())):
                raise ValueError("Unexpected archive member")
            seen.add(name)
            out = target.joinpath(*path.parts)
            if member.isdir():
                out.mkdir(mode=0o700, parents=True, exist_ok=True)
            else:
                out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with tf.extractfile(member) as src, out.open("xb") as dst:
                    while chunk := src.read(1024 * 1024):
                        dst.write(chunk)
                out.chmod(0o600)
    required = exact | {f"etc/{service}/{n}" for n in (
        "backend.env", "vapid.pem", "storage.key", "release.token")}
    if service.endswith("-test"):
        required.add(f"etc/{service}/proxy.token")
    required.add(f"var/lib/{service}/subscriptions.sqlite")
    if not all((target / p).is_file() for p in required):
        raise ValueError("Incomplete backup")


def verify_checksum(archive):
    archive = Path(archive)
    checksum = Path(str(archive) + ".sha256")
    if checksum.is_symlink() or not checksum.is_file():
        raise ValueError("Missing checksum")
    fields = checksum.read_text().strip().split(maxsplit=1)
    if len(fields) != 2 or not re.fullmatch("[0-9a-f]{64}", fields[0]):
        raise ValueError("Invalid checksum")
    # Never use an untrusted checksum file to select the input path.
    if fields[1] not in (archive.name, str(archive), "*" + archive.name):
        raise ValueError("Checksum names a different archive")
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != fields[0]:
            raise ValueError("Checksum mismatch")


if __name__ == "__main__":
    os.umask(0o077)
    verify_checksum(sys.argv[1])
    extract_backup(sys.argv[1], sys.argv[2], sys.argv[3])
