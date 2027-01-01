"""Find related plain text documents with bounded local reads."""

from collections import Counter
from math import log, sqrt
import os
from pathlib import Path
import re
import stat

from emberos.policy import local_path
from emberos.snapshot import private_recovery_path


_EXTENSIONS = {".txt", ".md", ".markdown"}
_MAX_ENTRIES = 4096
_MAX_DOCUMENTS = 64
_MAX_BYTES = 64 * 1024
_MAX_TERMS = 256
_WORDS = re.compile(r"[^\W\d_]{3,}")
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_STOP_WORDS = frozenset("""
about after all also and are been before but can could did does for from had has have
how into its may more most must not only other our out over said should some than that
the their them then there these they this those through too under use was were what
when where which who will with would you your
""".split())
_UNSAFE_ATTRIBUTES = (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_OFFLINE
                      | stat.FILE_ATTRIBUTE_REPARSE_POINT)

EXPLANATION = ("The preview assigns each group a number to keep document text private. "
               "Each pair in a group shares at least two terms and passes a similarity check.")


def _version(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read_terms(path):
    if path.name.startswith(".") or private_recovery_path(path):
        return None
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_ino
                or not 0 < info.st_size <= _MAX_BYTES
                or getattr(info, "st_file_attributes", 0) & _UNSAFE_ATTRIBUTES):
            return None
        local_path(str(path))
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_BINARY", 0))
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or _version(opened) != _version(info):
                return None
            data = stream.read(_MAX_BYTES + 1)
            if (len(data) != info.st_size or _version(os.fstat(stream.fileno())) != _version(info)
                    or _version(path.lstat()) != _version(info)):
                return None
        content = data.decode("utf-8-sig")
    except (OSError, ValueError):
        return None
    if _CONTROLS.search(content):
        return None
    terms = Counter(word for word in _WORDS.findall(content.casefold()) if word not in _STOP_WORDS)
    return (terms, info) if len(terms) >= 2 else None


def _related(left, right):
    products = [weight * right[word] for word, weight in left.items() if word in right]
    return len(products) >= 2 and sum(products) >= 0.40


def group_documents(root, cancelled):
    """Return groups, the versions read, and the count of files outside groups."""
    def checkpoint():
        if cancelled():
            raise InterruptedError("Stopped.")

    entries = []
    with os.scandir(root) as directory:
        for entry in directory:
            checkpoint()
            entries.append(entry)
            if len(entries) > _MAX_ENTRIES:
                raise ValueError(f"Select a folder with at most {_MAX_ENTRIES} entries.")

    documents = {}
    versions = {}
    file_count = 0
    for entry in sorted(entries, key=lambda item: item.name):
        checkpoint()
        if entry.is_dir(follow_symlinks=False):
            continue
        file_count += 1
        path = Path(entry.path)
        if path.suffix.lower() not in _EXTENSIONS:
            continue
        result = _read_terms(path)
        if result is None:
            continue
        documents[path], versions[path] = result
        if len(documents) > _MAX_DOCUMENTS:
            raise ValueError(f"Select a folder with at most {_MAX_DOCUMENTS} eligible documents.")

    # Use normalized term frequency and inverse document frequency. Bound each
    # vector before comparison, and visit the same paths in the same order.
    frequency = Counter(term for terms in documents.values() for term in terms)
    clusters = []
    vectors = {}
    for path, terms in documents.items():
        checkpoint()
        weights = {term: (1 + log(count)) * (1 + log((1 + len(documents)) / (1 + frequency[term])))
                   for term, count in terms.items()}
        strongest = sorted(weights, key=lambda term: (-weights[term], term))[:_MAX_TERMS]
        norm = sqrt(sum(weights[term] ** 2 for term in strongest))
        vectors[path] = {term: weights[term] / norm for term in strongest}
        for cluster in clusters:
            if all(_related(vectors[path], vectors[member]) for member in cluster):
                cluster.append(path)
                break
        else:
            clusters.append([path])

    occupied = {entry.name.casefold() for entry in entries}
    groups = {}
    number = 0
    for cluster in clusters:
        checkpoint()
        if len(cluster) < 2:
            continue
        while True:
            number += 1
            name = f"Content group {number:02d}"
            if name.casefold() not in occupied:
                break
        groups[name] = cluster
    return groups, versions, file_count - sum(map(len, groups.values()))
