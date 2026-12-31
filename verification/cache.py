"""Exercise the private query cache within and across invocations of the installed biro CLI."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import select
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time

from controls import SGR, plain_diff
from probe import MIXED

CANARY = "biro_private_document_37ac91"
RUST = 'fn main() { let ' + CANARY + ' = "🍣"; }\n'
CHANGED = RUST.replace("🍣", "new value").replace("main", "different_function")


def read_exact(fd, size, timeout=6):
    deadline = time.monotonic() + timeout
    data = bytearray()
    while len(data) < size:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            raise TimeoutError(f"received {len(data)} of {size} bytes before stdin pause")
        chunk = os.read(fd, size - len(data))
        if not chunk:
            raise EOFError(f"received {len(data)} of {size} bytes before stdin pause")
        data.extend(chunk)
    return bytes(data)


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


def highlighted(text):
    name = text.split()[1].split("(")[0]
    value = text.split('"')[1]
    return (f'\x1b[35mfn\x1b[0m \x1b[34m{name}\x1b[0m() {{ \x1b[35mlet\x1b[0m '
            f'{CANARY} = \x1b[33m"{value}"\x1b[0m; }}\n').encode()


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


def run(root, cached):
    env = dict(os.environ, XDG_CONFIG_HOME=str(root / "config"))

    def isolate(label):
        home = root / label
        home.mkdir(mode=0o700)
        env["XDG_CACHE_HOME"] = str(home)
        return home / "biro/queries-v1"

    def render(exe, text=RUST, language="rust"):
        proc = subprocess.run([exe, "--color=always", "-l", language],
                              input=text.encode(), cwd=root, env=env,
                              capture_output=True, check=True, timeout=6)
        assert not proc.stderr, proc.stderr[:200]
        assert (plain_diff(proc.stdout) if language == "diff" else SGR.sub(b"", proc.stdout)) == text.encode()
        return proc.stdout

    cache = isolate("serial")
    assert render(cached, language="biro-unregistered-language") == RUST.encode()
    assert render(cached, " \n") == b" \n"
    original = highlighted(RUST)
    changed = highlighted(CHANGED)
    assert render(cached) == original
    initial = snapshot(cache)
    assert render(cached, CHANGED) == changed
    assert snapshot(cache) == initial, "a new document rewrote the query cache"

    # Test both a truncated record and a same-size bit flip.
    for truncate in (True, False):
        for name, data in contents(initial).items():
            damaged = bytearray(data)
            damaged[len(data) // 2] ^= 1
            (cache / name).write_bytes(data[:3] if truncate else damaged)
        assert render(cached) == original
        assert contents(snapshot(cache)) == contents(initial), "cache not repaired"

    name, data = max(contents(initial).items(), key=lambda item: len(item[1]))
    entry = cache / name
    for malformed in invalid_records(name, data):
        entry.write_bytes(malformed)
        assert render(cached) == original
        assert entry.read_bytes() == data, "accepted a structurally invalid record"

    # An unsafe file must be left alone, even if it otherwise needs repair.
    entry.write_bytes(b"damaged")
    entry.chmod(0o644)
    assert render(cached) == original
    assert entry.read_bytes() == b"damaged" and stat.S_IMODE(entry.stat().st_mode) == 0o644
    entry.chmod(0o600)
    assert render(cached) == original
    assert entry.read_bytes() == data

    mixed = render(cached, MIXED, language="diff")
    for token in (b"\x1b[35mlet", b"\x1b[35mdef"):
        assert mixed.count(token) == 2
    assert b"\x1b[4;34mg\x1b[0m" in mixed
    expanded = snapshot(cache)
    assert initial.keys() < expanded.keys(), "missing new language entries"
    assert render(cached, MIXED, language="diff") == mixed
    assert snapshot(cache) == expanded

    # Change only query bytes, preserving path, length, and timestamps.
    private = root / "bin/biro"
    private.parent.mkdir()
    shutil.copy2(cached, private)
    data_dir = Path(env["KAKEHASHI_DATA_DIR"])
    isolated = root / "isolated"
    isolated.mkdir()
    (isolated / "parser").symlink_to(data_dir / "parser", target_is_directory=True)
    env["KAKEHASHI_DATA_DIR"] = str(isolated)
    query = isolated / "queries/rust/highlights.scm"
    query.parent.mkdir(parents=True)
    query.write_text('"let" @keyword\n')
    assert render(private) == RUST.replace("let", "\x1b[35mlet\x1b[0m").encode()
    before = snapshot(cache)
    stamp = query.stat()
    query.write_text('"let" @comment\n')
    os.utime(query, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert render(private) == RUST.replace("let", "\x1b[2mlet\x1b[0m").encode()
    new_keys = snapshot(cache).keys() - before.keys()
    assert new_keys, "query change did not produce a new key"

    # Stdin blocks between operands. Removing the on-disk entry lets us
    # distinguish compiled query reuse from a second compilation after Python.
    source = root / "test.rs"
    source.write_text(RUST)
    other = root / "test.py"
    other.write_text("def test(): pass\n")
    python_query = isolated / "queries/python/highlights.scm"
    python_query.parent.mkdir()
    python_query.write_text('"def" @keyword\n')
    first = RUST.replace("let", "\x1b[2mlet\x1b[0m").encode()
    # A regex may expand far beyond its source. The capture quantifiers
    # occupy a matrix of pattern_count * capture_count even for tiny queries.
    padding = ";" + "a" * 46000 + "\n"
    invalid = "(missing_node_a) @unused\n"
    partial = '"let" @comment\n' + invalid
    cases = [
        ("reuse", None),
        ("edit", None),
        ("regex", '((identifier) @comment (#match? @comment "nomatch"))\n'),
        ("patterns", "(identifier) @unused\n" * 513),
        ("matrix", "".join(f"(identifier) @c{i}\n" for i in range(190))),
        ("partial", partial),
        ("partial-edit", partial),
        ("all-invalid", partial),
        ("partial-regex", '((identifier) @comment (#match? @comment "nomatch"))\n' + invalid),
        # The source fits alone. The skipped text pushes it past 64 KiB.
        ("diagnostic-size", '"let" @comment\n(missing_node) @' + "x" * 36000 + "\n"),
        ("saturated", '"let" @comment\n' + padding),
    ]
    for case, replacement in cases:
        if replacement:
            cache = isolate(case)
            query.write_text(replacement)
            first = render(private)
            new_keys = set(snapshot(cache))
            if replacement == partial or case == "diagnostic-size":
                assert first == RUST.replace("let", "\x1b[2mlet\x1b[0m").encode(), case
        python_line = b"\x1b[35mdef\x1b[0m test(): pass\n"
        cmd = [private, "--color=always", source, other, "-", source]
        expected = (first, python_line)
        expected_tail = RUST.replace("let", "\x1b[35mlet\x1b[0m").encode() if case == "edit" else first
        if case == "all-invalid":
            expected_tail = RUST.encode()
        python_keys = set()
        if case == "saturated":
            # Two Python queries fit together, but adding Rust exceeds
            # 128 KiB. Rust should survive and both Python entries should go.
            python_query.write_text('"def" @keyword\n' + padding)
            python_query.with_name("injections.scm").write_text("(identifier) @unused\n" + padding)
            cmd = [private, "--color=always", other, source, "-", source]
            expected = (python_line, first)
        if case in ("reuse", "saturated"):
            before_python = snapshot(cache)
            assert render(private, other.read_text(), language="python") == python_line
            python_keys = snapshot(cache).keys() - before_python.keys()
            assert len(python_keys) == (2 if case == "saturated" else 1), case
            cmd.append(other)
            expected_tail += python_line
        with subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, bufsize=0) as proc:
            try:
                prefix = b"".join(expected)
                assert read_exact(proc.stdout.fileno(), len(prefix)) == prefix, case
                if case == "edit":
                    query.write_text('"let" @keyword\n')
                    os.utime(query, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                else:
                    for key in new_keys | python_keys:
                        (cache / key).unlink()
                if case == "partial":
                    # Identical content from a new file still matches.
                    alternate = root / "alternate.scm"
                    alternate.write_text(partial)
                    query.unlink()
                    query.symlink_to(alternate)
                elif case == "partial-edit":
                    query.write_text(partial.replace("node_a", "node_b"))
                elif case == "all-invalid":
                    query.write_text(invalid)
                tail, err = proc.communicate(input=b"", timeout=6)
            finally:
                if proc.poll() is None:
                    proc.kill()
        expected_err = b"biro: highlighting unavailable\n" if case == "all-invalid" else b""
        assert proc.returncode == 0 and err == expected_err, (case, proc.returncode, err)
        assert tail == expected_tail, case
        for key in python_keys:
            assert (cache / key).exists() == (case == "saturated"), (case, key)
        if case == "partial":
            query.unlink()
        if case not in ("edit", "all-invalid"):
            for key in new_keys:
                assert (cache / key).exists() == (case not in ("reuse", "partial", "saturated")), case

    env["KAKEHASHI_DATA_DIR"] = str(data_dir)

    if sys.platform == "linux":
        # Modify the image without changing the grammar. The old and new
        # files have identical paths, sizes, timestamps and language ABI.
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
                assert render(cached) == original
                keys = snapshot(private).keys()
                if marker == b"A":
                    previous = keys
                else:
                    assert previous < keys, "parser replacement reused old key"
            env["KAKEHASHI_DATA_DIR"] = str(data_dir)

    # Race cold writers, then confirm another process reuses the complete files.
    parallel = isolate("parallel")
    with ThreadPoolExecutor(max_workers=4) as workers:
        assert list(workers.map(render, [cached] * 4)) == [original] * 4
    written = snapshot(parallel)
    assert contents(written) == contents(initial)
    assert render(cached, CHANGED) == changed
    assert snapshot(parallel) == written

    unsafe = isolate("unsafe")
    unsafe.mkdir(mode=0o700, parents=True)
    unsafe.chmod(0o777)
    assert render(cached) == original
    assert not list(unsafe.iterdir()), "wrote into an unsafe directory"
    link = isolate("symlink")
    link.parent.mkdir(mode=0o700)
    target = root / "target"
    target.mkdir(mode=0o700)
    link.symlink_to(target, target_is_directory=True)
    assert render(cached) == original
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
        assert render(cached) == original
        assert contents(snapshot(home / suffix / "biro/queries-v1")) == contents(initial)
    print("query cache: reuse, repair, mixed diff, invalidation, concurrency, permissions, defaults passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cached", type=Path, help="path to installed bin/biro")
    args = parser.parse_args()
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
        run(Path(work).resolve(), args.cached.resolve(strict=True))
