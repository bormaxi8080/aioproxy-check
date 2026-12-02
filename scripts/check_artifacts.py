"""Reject unexpected distribution members and common credential material.

An allowlist bounds what can ship. This is a release check, not proof that
arbitrary secrets can be recognized. Synthetic README URL examples are allowed.
"""

from pathlib import Path, PurePosixPath
import re
import stat
import tarfile
from urllib.parse import urlsplit
import zipfile


def check_content(data, *, documentation=False, canaries=()):
    text = data.decode("utf-8", errors="replace")
    for value in canaries:
        if value and value in text:
            raise ValueError("Artifact contains a credential canary")
    if re.search(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\b(?:ghp_[A-Za-z0-9]{30,}|sk-proj-[A-Za-z0-9_-]{30,})", text):
        raise ValueError("Artifact contains private key or token material")
    for match in re.finditer(r"(?:https?|socks[45]h?)://[^\s<>`\"']+@[^\s<>`\"']+", text):
        url = urlsplit(match.group())
        synthetic = (((url.hostname or "").endswith((".example", ".example.com")) or
                      url.hostname == "2001:db8::1") and
                     (url.username, url.password) == ("demo", "synthetic")) or (
                         url.hostname == "host" and (url.username, url.password) == ("login", "pass"))
        if not (documentation and synthetic):
            raise ValueError("Artifact contains an authenticated URL")


def check_distribution(path, *, source_root=None):
    path = Path(path)
    wheel = path.suffix == ".whl"
    if wheel:
        with zipfile.ZipFile(path) as archive:
            if any(stat.S_ISLNK(item.external_attr >> 16) for item in archive.infolist()):
                raise ValueError("Distribution contains a symbolic link")
            members = [(item.filename, archive.read(item)) for item in archive.infolist() if not item.is_dir()]
    else:
        with tarfile.open(path) as archive:
            if any(not (item.isfile() or item.isdir()) for item in archive.getmembers()):
                raise ValueError("Distribution contains a link or special file")
            members = [(item.name.split("/", 1)[1], archive.extractfile(item).read())
                       for item in archive.getmembers() if item.isfile()]
    if len({name for name, _ in members}) != len(members):
        raise ValueError("Distribution contains duplicate paths")
    for name, data in members:
        parts = PurePosixPath(name).parts
        if ".." in parts or name.startswith("/"):
            raise ValueError("Unsafe archive path")
        if wheel:
            allowed = (name.startswith("aioproxycheck/") and name.endswith(".py")) or (
                len(parts) >= 2 and parts[0].endswith(".dist-info") and
                (parts[1] in {"METADATA", "WHEEL", "RECORD", "entry_points.txt"} or
                 parts[1:] == ("licenses", "LICENSE")))
        else:
            allowed = name in {"pyproject.toml", "pyproject.toml.orig", "README.md", "LICENSE", "PKG-INFO"} or (
                name.startswith("src/aioproxycheck/") and name.endswith(".py"))
        if not allowed:
            raise ValueError("Unexpected distribution member: " + name)
        check_content(data, documentation=name in {"README.md", "PKG-INFO"} or name.endswith("/METADATA"))
        if source_root is not None:
            source = ("src/" + name if wheel else name)
            if source.startswith("src/aioproxycheck/") or name == "README.md":
                if (Path(source_root) / source).read_bytes() != data:
                    raise ValueError("Distribution bytes differ from source: " + name)
    return len(members)


if __name__ == "__main__":
    import sys
    for argument in sys.argv[1:]:
        print(Path(argument).name, check_distribution(argument), "members checked")
