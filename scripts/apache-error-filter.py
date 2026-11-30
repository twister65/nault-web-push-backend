#!/usr/bin/python3 -I
"""Allowlist-only Apache piped error logger for a dedicated Nault vhost."""
import grp
import os
import re
import stat
import sys
from datetime import datetime, timezone

LOG = "/var/log/apache2/nault-push-redacted.log"
MAX_LINE = 65536
MODULES = {b"security2", b"authz_core", b"core", b"proxy", b"proxy_http",
           b"ssl", b"rewrite", b"reqtimeout"}
LEVELS = {b"emerg", b"alert", b"crit", b"error", b"warn", b"notice",
          b"info", b"debug"}
PREFIX = re.compile(rb"^\[([a-z0-9_]+):([a-z]+)\] (.*)")


def classify(raw):
    module, level, event = "other", "unknown", "apache_event"
    match = PREFIX.match(raw)
    if match:
        if match[1] in MODULES:
            module = match[1].decode("ascii")
        if match[2] in LEVELS:
            level = match[2].decode("ascii")
        if module == "security2":
            event = "waf_block" if match[3].startswith(
                b"ModSecurity: Access denied"
            ) else "waf_event"
    return module, level, event


def records(stream):
    """Bound memory; drain oversized lines without parsing their fragments."""
    while True:
        raw = stream.readline(MAX_LINE + 1)
        if not raw:
            return
        if len(raw) > MAX_LINE:
            while not raw.endswith(b"\n"):
                raw = stream.readline(MAX_LINE + 1)
                if not raw:
                    break
            yield ("other", "unknown", "apache_event")
        else:
            yield classify(raw)


def format_record(record):
    module, level, event = record
    timestamp = datetime.now(timezone.utc).isoformat()
    return f"{timestamp} module={module} level={level} event={event}\n"


def append_record(record, gid):
    # Reopen on every event for compatibility with rename/create log rotation.
    # The directory must be root-owned and not writable by untrusted users.
    fd = os.open(LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT |
                 os.O_NOFOLLOW | os.O_NONBLOCK, 0o640)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o027:
            raise OSError("unsafe log target")
        if info.st_gid != gid:
            os.fchown(fd, 0, gid)
        data = format_record(record).encode("ascii")
        if os.write(fd, data) != len(data):
            raise OSError("short log write")
    finally:
        os.close(fd)


def main():
    os.umask(0o027)
    try:
        if os.geteuid() != 0:
            raise OSError("root required")
        gid = grp.getgrnam("adm").gr_gid
        for record in records(sys.stdin.buffer):
            append_record(record, gid)
    except (OSError, KeyError):
        # Never echo the original message or exception details to stderr.
        print("nault-push error logger: output unavailable", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
