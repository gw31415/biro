"""Exercise the private query cache across fresh biro-tokens processes against stock LSP."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile

from probe import MIXED, RUNTIME, request_tokens

PROFILE = RUNTIME / "kakehashi.toml"
CANARY = "biro_private_document_37ac91"
RUST = 'fn main() { let ' + CANARY + ' = "🍣"; }\n'
CHANGED = RUST.replace("🍣", "new value").replace("main", "different_function")


def snapshot(directory):
    for folder in (directory.parent, directory):
        info = folder.lstat()
        assert stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700, folder
        assert info.st_uid == os.geteuid(), folder
    entries = {}
    for path in directory.iterdir():
        assert re.fullmatch("[0-9a-f]{64}", path.name), path
        assert path.is_file() and not path.is_symlink(), path
        info = path.stat()
        assert info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600, path
        assert info.st_nlink == 1, path
        data = path.read_bytes()
        assert data[:32] == hashlib.sha256(bytes.fromhex(path.name) + data[32:]).digest(), path
        assert data and CANARY.encode() not in data, path
        entries[path.name] = (info.st_ino, info.st_mtime_ns, data)
    assert entries, "no query cache files"
    return entries


def contents(entries):
    return {name: value[2] for name, value in entries.items()}


def native_tokens(exe, root, profile, language, text, env):
    proc = subprocess.run([exe, profile, language, "stdin"], input=text.encode(), cwd=root,
                          env=env, capture_output=True, check=True, timeout=6)
    types, mods, result = json.loads(proc.stdout)
    assert all(isinstance(names, list) and all(isinstance(s, str) for s in names)
               for names in (types, mods))
    if result is None:
        return []
    data = result["data"]
    assert isinstance(data, list) and all(type(n) is int and 0 <= n < 2**31 for n in data)
    lines = [line.encode("utf-16-le") for line in text.split("\n")]
    rows = []
    row = col = end = 0
    for dy, dx, length, kind, bits in zip(*[iter(data)] * 5, strict=True):
        row += dy
        col = dx if dy else col + dx
        assert dy or col >= end
        end = col + length
        assert length and 2 * end <= len(lines[row]) and bits < 1 << len(mods)
        token = lines[row][2 * col:2 * end].decode("utf-16-le")
        names = [types[kind], *(m for i, m in enumerate(mods) if bits & (1 << i))]
        rows.append((row, col, ".".join(names), token))
    return rows


def invalid_records(name, data):
    # Recompute checksums to test analysis.h independently of the outer digest.
    body = data[32:]
    steps, patterns, repeats = struct.unpack_from("<III", body)
    assert len(body) == 12 + steps + patterns + 2 * repeats
    assert steps and patterns
    for offset in (0, 4, 8, 12, 12 + steps):
        broken = bytearray(body)
        broken[offset] ^= 0x80
        yield hashlib.sha256(bytes.fromhex(name) + broken).digest() + broken


def run(root, cached, stock):
    env = os.environ.copy()

    def isolate(label):
        home = root / label
        home.mkdir(mode=0o700)
        env["XDG_CACHE_HOME"] = str(home)
        return home / "biro/queries-v1"

    def tokens(exe, text=RUST, profile=PROFILE, language="rust"):
        if exe == stock:
            return request_tokens(exe, root, profile, "stdin", language, text)
        return native_tokens(exe, root, profile, language, text, env)

    cache = isolate("serial")
    assert not tokens(cached, language="biro-unregistered-language")
    assert not tokens(cached, " \n")
    original = tokens(stock)
    changed = tokens(stock, CHANGED)
    assert (0, 12, "keyword", "let") in original and changed and changed != original
    assert tokens(cached) == original
    initial = snapshot(cache)
    assert tokens(cached, CHANGED) == changed
    assert snapshot(cache) == initial, "a new document rewrote the query cache"

    # Test both a truncated record and a same-size bit flip.
    for truncate in (True, False):
        for name, data in contents(initial).items():
            damaged = bytearray(data)
            damaged[len(data) // 2] ^= 1
            (cache / name).write_bytes(data[:3] if truncate else damaged)
        assert tokens(cached) == original
        assert contents(snapshot(cache)) == contents(initial), "cache not repaired"

    name, data = max(contents(initial).items(), key=lambda item: len(item[1]))
    entry = cache / name
    for malformed in invalid_records(name, data):
        entry.write_bytes(malformed)
        assert tokens(cached) == original
        assert entry.read_bytes() == data, "accepted a structurally invalid record"

    # An unsafe file must be left alone, even if it otherwise needs repair.
    entry.write_bytes(b"damaged")
    entry.chmod(0o644)
    assert tokens(cached) == original
    assert entry.read_bytes() == b"damaged" and stat.S_IMODE(entry.stat().st_mode) == 0o644
    entry.chmod(0o600)
    assert tokens(cached) == original
    assert entry.read_bytes() == data

    mixed = tokens(stock, MIXED, language="diff")
    assert {(4, 5, "keyword", "let"), (5, 5, "keyword", "let"),
            (10, 1, "keyword", "def"), (11, 5, "function", "g")} <= set(mixed)
    assert tokens(cached, MIXED, language="diff") == mixed
    expanded = snapshot(cache)
    assert initial.keys() < expanded.keys(), "missing new language entries"
    assert tokens(cached, MIXED, language="diff") == mixed
    assert snapshot(cache) == expanded

    # Change only query bytes, preserving path, length, and timestamps.
    profile = root / PROFILE.name
    shutil.copyfile(PROFILE, profile)
    query = root / "queries/rust/highlights.scm"
    query.parent.mkdir(parents=True)
    query.write_text('"let" @keyword\n')
    assert tokens(cached, profile=profile) == tokens(stock, profile=profile) == [(0, 12, "keyword", "let")]
    before = snapshot(cache)
    stamp = query.stat()
    query.write_text('"let" @comment\n')
    os.utime(query, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert tokens(cached, profile=profile) == tokens(stock, profile=profile) == [(0, 12, "comment", "let")]
    assert snapshot(cache).keys() - before.keys(), "query change did not produce a new key"

    if sys.platform == "linux":
        # Modify the image without changing the grammar. The old and new
        # files have identical paths, sizes, timestamps and language ABI.
        data_dir = Path(env["KAKEHASHI_DATA_DIR"])
        grammar = data_dir / "parser/rust.so"
        if grammar.is_file():
            copy = root / "data"
            (copy / "parser").mkdir(parents=True)
            (copy / "queries").symlink_to(data_dir / "queries", target_is_directory=True)
            env["KAKEHASHI_DATA_DIR"] = str(copy)
            local = copy / "parser/rust.so"
            private = isolate("grammar")
            for marker in (b"A", b"B"):
                local.write_bytes(grammar.read_bytes() + marker)
                os.utime(local, (1, 1))
                assert tokens(cached) == original
                keys = snapshot(private).keys()
                if marker == b"A":
                    previous = keys
                else:
                    assert previous < keys, "parser replacement reused old key"
            env["KAKEHASHI_DATA_DIR"] = str(data_dir)

    # Race cold writers, then confirm another process reuses the complete files.
    parallel = isolate("parallel")
    with ThreadPoolExecutor(max_workers=4) as workers:
        assert list(workers.map(tokens, [cached] * 4)) == [original] * 4
    written = snapshot(parallel)
    assert contents(written) == contents(initial)
    assert tokens(cached, CHANGED) == changed
    assert snapshot(parallel) == written

    unsafe = isolate("unsafe")
    unsafe.mkdir(mode=0o700, parents=True)
    unsafe.chmod(0o777)
    assert tokens(cached) == original
    assert not list(unsafe.iterdir()), "wrote into an unsafe directory"
    link = isolate("symlink")
    link.parent.mkdir(mode=0o700)
    target = root / "target"
    target.mkdir(mode=0o700)
    link.symlink_to(target, target_is_directory=True)
    assert tokens(cached) == original
    assert link.is_symlink() and not list(target.iterdir()), "followed a cache symlink"

    suffix = "Library/Caches" if sys.platform == "darwin" else ".cache"
    for mode in ("unset", "empty"):
        home = root / mode
        home.mkdir(mode=0o700)
        env["HOME"] = str(home)
        if mode == "unset":
            env.pop("XDG_CACHE_HOME", None)
        else:
            env["XDG_CACHE_HOME"] = ""
        assert tokens(cached) == original
        assert contents(snapshot(home / suffix / "biro/queries-v1")) == contents(initial)
    print("query cache: reuse, repair, injections, invalidation, concurrency, permissions, defaults passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cached", type=Path, help="path to biro-tokens")
    parser.add_argument("stock", type=Path, help="path to unmodified kakehashi 1.1.0")
    args = parser.parse_args()
    if not args.stock.is_file():
        parser.error("pass the stock kakehashi 1.1.0 executable")
    if not __debug__:
        parser.error("run without -O")
    if "KAKEHASHI_DATA_DIR" not in os.environ:
        base = Path.home() / ("Library/Application Support" if sys.platform == "darwin" else ".local/share")
        if sys.platform != "darwin" and os.path.isabs(os.environ.get("XDG_DATA_HOME", "")):
            base = Path(os.environ["XDG_DATA_HOME"])
        os.environ["KAKEHASHI_DATA_DIR"] = str(base / "kakehashi")
    if not os.path.isabs(os.environ["KAKEHASHI_DATA_DIR"]):
        parser.error("KAKEHASHI_DATA_DIR must be absolute")
    with tempfile.TemporaryDirectory() as work:
        run(Path(work).resolve(), args.cached.resolve(strict=True), args.stock.resolve(strict=True))
