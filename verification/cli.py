"""Black-box tests for the built Blood executable. No third-party Python modules."""
from contextlib import contextmanager
import os
from pathlib import Path
import pty
import random
import resource
import select
import signal
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tty
import unittest

import probe
from controls import END, NEW, OLD, SGR, plain_diff

HERE = Path(__file__).resolve().parent
BIN = HERE.parent / "build/bin/biro"
COLOR = "--color=always"
RESET = b"\x1b[0m"
SAMPLE = b"let x = 1;\n"
KEYWORD = b"\x1b[35mlet" + RESET
HIGHLIGHTED = KEYWORD + b" x = \x1b[36m1\x1b[0m;\n"
LIMIT = 1 << 20
FILES = b"--- a.rs\n+++ b.rs\n"
HEADER = FILES + b"@@ -1 +1 @@\n"
PAIR = HEADER + b"-foo = 1;\n+foo = 2;\n"
NOTE = b"\\ No newline at end of file\n"


def escaped(raw):
    text = raw.decode("utf-8", "surrogateescape")
    out = bytearray()
    for i, ch in enumerate(text):
        n = ord(ch)
        if ch in "\t\n" or (ch == "\r" and text[i+1:i+2] == "\n"):
            out.append(n)
        elif n < 32 or n == 127 or 0xDC80 <= n <= 0xDCFF:
            out.extend(f"\\x{n & 255:02X}".encode())
        elif (128 <= n <= 159 or n in (0x61C, 0x200E, 0x200F) or
              0x202A <= n <= 0x202E or 0x2066 <= n <= 0x2069):
            out.extend(f"\\u{{{n:02X}}}".encode())
        else:
            out.extend(ch.encode())
    return bytes(out)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.cache = self.root / "cache"
        self.cache.mkdir(mode=0o700)
        self.env = dict(os.environ, TERM="xterm", NO_COLOR="", TMPDIR=str(self.root),
                        XDG_CONFIG_HOME=str(self.root / "config"),
                        XDG_CACHE_HOME=str(self.cache), PATH=str(self.root))

    def cli(self, *args, data=SAMPLE, code=0, err=False, env=None, binary=None):
        proc = subprocess.run([binary or BIN, *args], cwd=self.root, input=data,
                              env=self.env if env is None else env,
                              capture_output=True, timeout=6)
        self.assertEqual(proc.returncode, code, (args, proc.stderr[:500]))
        self.assertEqual(bool(proc.stderr), err, (args, proc.stderr[:500]))
        if err and code == 0:
            self.assertEqual(proc.stderr, b"biro: highlighting unavailable\n")
        return proc.stdout

    def private_install(self):
        prefix = self.root / "local install"
        executable = prefix / "bin/biro"
        executable.parent.mkdir(parents=True)
        shutil.copy2(BIN, executable)
        share = prefix / "share/biro"
        share.mkdir(parents=True)
        return executable, share


class CLI(Fixture):
    def setUp(self):
        super().setUp()
        self.data = self.root / "no grammars"
        self.data.mkdir()
        self.env["KAKEHASHI_DATA_DIR"] = str(self.data)

    def test_options(self):
        self.assertIn(b"--color", self.cli("-h"))
        self.assertEqual(self.cli("--help"), self.cli("-h"))
        for args in [("-q",), ("--language",), ("-l", ".."),
                     ("-l", "a/b"), ("--help", "-"), ("-l", "x", "-l", "y"),
                     ("--color=nope",), ("--color=never", COLOR)]:
            self.assertEqual(self.cli(*args, code=2, err=True), b"")
        self.assertEqual(self.cli("missing", code=1, err=True), b"")
        self.assertEqual(self.cli("-"), SAMPLE)
        self.assertEqual(self.cli("--color=never"), SAMPLE)
        self.assertEqual(self.cli(COLOR, data=b""), b"")
        self.assertFalse(any(self.cache.iterdir()))

    def test_concatenation(self):
        (self.root / "first").write_bytes(b"left")
        (self.root / "empty").touch()
        (self.root / "--help").write_bytes(b"right\n")
        for mode in ("--color=never", COLOR):
            self.assertEqual(self.cli(mode, "--", "first", "empty", "-", "--help", "-", "first",
                                      data=b"middle"), b"leftmiddleright\nleft")
            self.assertEqual(self.cli(mode, "first", "first", data=b"ignored"), b"leftleft")
            self.assertEqual(self.cli(mode, "first", "missing", "-", "first", data=b"!",
                                      code=1, err=True), b"left!left")

    def test_unavailable(self):
        args = (COLOR, "-l", "rust")
        self.assertEqual(self.cli(*args), SAMPLE)
        self.assertEqual(self.cli(COLOR, "-l", "unknown-language"), SAMPLE)
        for value in (".", os.fsdecode(b"/bad\xff")):
            env = dict(self.env, KAKEHASHI_DATA_DIR=value)
            self.assertEqual(self.cli(*args, env=env, err=True), SAMPLE)
            self.assertEqual(self.cli("--color=never", "-l", "rust", env=env), SAMPLE)
        executable, share = self.private_install()
        profile = share / "kakehashi.toml"
        for content in (b"[bad", b"", b"x" * 65537, None):
            if content is None:
                profile.unlink()
            else:
                profile.write_bytes(content)
            self.assertEqual(self.cli(*args, binary=executable), SAMPLE)
        self.assertEqual(self.cli("--color=never", binary=executable), SAMPLE)

    def test_invalid_parser(self):
        parser = self.data / "parser"
        parser.mkdir()
        for suffix in ("so", "dylib"):
            (parser / f"rust.{suffix}").write_bytes(b"invalid library")
        self.assertEqual(self.cli(COLOR, "-l", "rust", err=True), SAMPLE)

    def test_bytes(self):
        noisy = random.Random(42).randbytes(200000)
        tests = [noisy, bytes(range(256)), b"\r\n\t\x1b[0m\0\r\x7f\xc2\x9b",
                 b"\xe2\x82\xac\xf0\x80\x80", b"\xed\xa0\x80", b"x\x1b]0;hidden\x07"]
        for raw in tests:
            self.assertTrue(self.cli(COLOR, data=raw) == escaped(raw))
            for args in ((), ("--color=auto",), ("--color=never", "-l", "diff")):
                self.assertTrue(self.cli(*args, data=raw) == raw, (args, raw[:40]))
        for at in [65533, 65534, 65535, LIMIT - 1, LIMIT]:
            raw = b"a" * at + "🍣\r\n".encode() + b"\xff"
            self.assertTrue(self.cli(COLOR, data=raw) == raw[:-1] + b"\\xFF")
            self.assertTrue(self.cli("--color=never", data=raw) == raw)
        self.assertFalse(any(self.cache.iterdir()))

    def test_redirected_file(self):
        raw = bytes(range(256)) * 4097
        path = self.root / "binary.rs"
        path.write_bytes(raw)
        env = dict(self.env, NO_COLOR="1", TERM="dumb", KAKEHASHI_DATA_DIR=".")
        for mode in ("--color=auto", "--color=never"):
            with tempfile.TemporaryFile() as target:
                proc = subprocess.run([BIN, mode, "-l", "rust", path, "-", path],
                                      input=SAMPLE, stdout=target, stderr=subprocess.PIPE,
                                      env=env, timeout=6, check=True)
                self.assertEqual(proc.stderr, b"")
                target.seek(0)
                self.assertTrue(target.read() == raw + SAMPLE + raw)
        self.assertFalse(any(self.cache.iterdir()))

    def test_short_ascii_runs(self):
        # Move each stop through all 32 lanes, including the first lane
        # after a complete printable block and the short scalar tail.
        stops = (b"\t", b"\n", b"\x1b", b"\xff", b"\r", b"\r\n", b"\x7f", b"\xc2\x9b",
                 b"\xe2\x80\xae", b"\xf0\x9f", "€日本語".encode())
        for stop in stops:
            with self.subTest(stop=stop):
                raw = b"".join(b"\x1b[0m" + b"a" * n + stop + b"X\t\n" for n in range(68))
                expected = escaped(raw)
                self.assertEqual(self.cli(COLOR, data=raw), expected)

    def test_whitespace_after_escape(self):
        lines = (b"\t", b"\n", b"x\n", b"x\r\n", b"xxx\r\n", b"xxxxx\r\n", b"ab\tc\td\t")
        raw = b"".join(b"\x1b" + line * count + b"\xff" for line in lines
                       for count in (1, 2, 3, 4, 5, 8192 // len(line)))
        raw += b"".join(b"\x1b" + space * n + stop for n in range(1, 68)
                        for space in (b"\t", b"\n") for stop in (b"\0", b"\x7f"))
        expected = escaped(raw)
        self.assertEqual(self.cli(COLOR, data=raw), expected)

    def test_mixed_runs(self):
        # Exercise every alignment of CRLF after a group of single-byte
        # escapes, including a CR at the end of a SIMD block.
        dense = b"".join(b"\x7f\0\xff\r" * 32 + b"\x1b" * offset + b"\r\n" for offset in range(32))
        # A malformed continuation may follow a long, valid non-ASCII run.
        # The lead and any valid continuations must be escaped separately.
        prefix = "“日本語” • © € ★".encode() * 16
        sparse = b"".join(prefix + lead + b"X" + b"a" * 300 + b"\xff" for lead in
                          (b"\xc2", b"\xe2\x80", b"\xf0\x90\x80", b"\xed\xa0", b"\xf4\x90"))
        raw = (dense + sparse + "\u061c\u200e\u202e\u2069\x9b".encode()) * 30
        path = self.root / "binary"
        path.write_bytes(raw)
        for mode, expected in ((COLOR, escaped(raw)), ("--color=never", raw)):
            self.assertTrue(self.cli(mode, path) == expected)
            self.assertTrue(self.cli(mode, data=raw) == expected)

    def test_sparse_escapes_across_files(self):
        # A harmless candidate, a long gap and a real bidi control. The
        # trailing run can be written directly from the input buffer.
        sparse = ("€" + "a" * 4096 + "©" + "b" * 256 + "\u202e").encode()
        first = sparse.ljust(65536, b"z")
        (self.root / "large").write_bytes(first)
        (self.root / "small").write_bytes(b"\xff")
        for mode, render in ((COLOR, escaped), ("--color=never", bytes)):
            output = self.cli(mode, "large", "missing", "small", "-", "large",
                              data=b"\x1b", code=1, err=True)
            self.assertTrue(output == render(first + b"\xff\x1b" + first))

    def test_operand_boundaries(self):
        parts = [b"\r", b"\n\xe2\x80", b"\xae\0", b"\xc2", b"\x9f"]
        for index, raw in enumerate(parts):
            (self.root / str(index)).write_bytes(raw)
        for mode, render in ((COLOR, escaped), ("--color=never", bytes), ("--color=auto", bytes)):
            self.assertEqual(self.cli(mode, "0", "1", "-", "3", "4", "-", data=parts[2]),
                             b"".join(map(render, parts)))

    def test_read_error(self):
        # Reading a directory fails after open on Linux and macOS.
        (self.root / "last").write_bytes(b"\xff")
        for mode, render in ((COLOR, escaped), ("--color=never", bytes), ("--color=auto", bytes)):
            self.assertEqual(self.cli(mode, "-", ".", "last", code=1, err=True), SAMPLE + render(b"\xff"))
            with open(os.devnull, "wb") as source:
                proc = subprocess.run([BIN, mode, "-", "last"], stdin=source, cwd=self.root,
                                      capture_output=True, env=self.env, timeout=4)
                self.assertEqual((proc.returncode, proc.stdout), (1, render(b"\xff")))
                self.assertTrue(proc.stderr)

    def test_self_append(self):
        # Bound even a regressed executable that keeps reading its own writes.
        def limit_output():
            resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096))

        target = self.root / "out"
        target.touch()
        (self.root / "alias").hardlink_to(target)
        (self.root / "first").write_bytes(b"A")
        (self.root / "last").write_bytes(b"B")
        for mode in ("--color=auto", "--color=never", COLOR):
            for operand in ("out", "alias", "-"):
                with self.subTest(mode=mode, operand=operand):
                    target.write_bytes(b"original")
                    with target.open("rb") as source, target.open("ab") as sink:
                        proc = subprocess.run([BIN, mode, "first", operand, "last"],
                                              cwd=self.root, env=self.env, stdin=source, stdout=sink,
                                              stderr=subprocess.PIPE, timeout=4, preexec_fn=limit_output)
                    self.assertEqual(proc.returncode, 1)
                    self.assertTrue(proc.stderr)
                    self.assertEqual(target.read_bytes(), b"originalAB")

    @unittest.skipUnless(sys.platform == "linux" and hasattr(socket, "SOCK_SEQPACKET"),
                         "Linux UNIX sequenced packets")
    def test_socket_transfer(self):
        @contextmanager
        def channel(size):
            rx, tx = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with rx, tx:
                # Linux doubles the request, subject to wmem_max. UNIX packet
                # payloads must fit the effective send buffer minus 32 bytes.
                tx.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, size)
                if tx.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF) < size + 32:
                    self.skipTest(f"send buffer too small for a {size}-byte packet")
                yield rx, tx

        data = bytes(range(256)) * 1024
        message = data[:100_000]
        path = self.root / "binary"
        path.write_bytes(data)
        for mode in ("--color=auto", "--color=never"):
            with self.subTest(mode=mode, direction="input"):
                with channel(len(message)) as (rx, tx):
                    tx.settimeout(4)
                    self.assertEqual(tx.send(message), len(message))
                    tx.shutdown(socket.SHUT_WR)
                    proc = subprocess.run([BIN, mode], stdin=rx, capture_output=True,
                                          env=self.env, timeout=4, check=True)
                    self.assertEqual(proc.stderr, b"")
                    self.assertTrue(proc.stdout == message, len(proc.stdout))
            with self.subTest(mode=mode, direction="output"):
                with channel(64 * 1024) as (rx, tx), subprocess.Popen(
                        [BIN, mode, path], stdout=tx, env=self.env, stderr=subprocess.PIPE) as proc:
                    tx.close()
                    output = bytearray()
                    deadline = time.monotonic() + 4
                    try:
                        while len(output) <= len(data):
                            rx.settimeout(max(0, deadline - time.monotonic()))
                            packet = rx.recv(len(data) + 1)
                            if not packet:
                                break
                            output.extend(packet)
                        self.assertEqual(proc.communicate(timeout=1), (None, b""))
                        self.assertEqual(proc.returncode, 0)
                        self.assertTrue(output == data, len(output))
                    finally:
                        if proc.poll() is None:
                            proc.kill()

    def test_shared_device(self):
        with open(os.devnull, "rb") as source, open(os.devnull, "wb") as sink:
            proc = subprocess.run([BIN, os.devnull, "-"], env=self.env, stdin=source,
                                  stdout=sink, stderr=subprocess.PIPE, timeout=4)
            self.assertEqual((proc.returncode, proc.stderr), (0, b""))

    def test_output_error(self):
        # A read-only descriptor fails writes even on systems without /dev/full.
        with open(os.devnull, "rb") as sink:
            for mode in (COLOR, "--color=auto", "--color=never"):
                proc = subprocess.run([BIN, mode], input=SAMPLE, stdout=sink, stderr=subprocess.PIPE,
                                      env=self.env, timeout=4)
                self.assertEqual(proc.returncode, 1)
                self.assertTrue(proc.stderr)

    def test_pipe_closed(self):
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        try:
            # EPIPE must stop processing before the next open, preserving
            # an earlier input failure if one occurred.
            os.mkfifo(self.root / "unread")
            for mode in (COLOR, "--color=auto", "--color=never"):
                for before in ([], ["missing"]):
                    p = subprocess.run([BIN, mode, *before, "-", "unread"], cwd=self.root,
                                       input=b"\x7f\xff" * 50000, stdout=write_fd,
                                       stderr=subprocess.PIPE, env=self.env, timeout=4)
                    self.assertEqual((p.returncode, bool(p.stderr)), (len(before), bool(before)))
        finally:
            os.close(write_fd)

    def test_removed_options(self):
        help_text = self.cli("--help")
        for args in [("-y",), ("--side-by-side",), ("-W", "20"), ("-W20",),
                     ("--width", "20"), ("--width=20",), ("-y", "-W20")]:
            self.assertNotIn(args[0].encode(), help_text)
            self.assertEqual(self.cli(*args, data=PAIR, code=2, err=True), b"")
        (self.root / "-y").write_bytes(PAIR)
        self.assertEqual(self.cli("--", "-y"), PAIR)

    def test_without_assets(self):
        patch = probe.PATCH.encode()
        out = self.cli(COLOR, data=patch)
        self.assertIn(b"\x1b[31m-" + RESET, out)
        self.assertIn(b"\x1b[32m+" + RESET, out)
        self.assertNotIn(KEYWORD, out)
        plain = plain_diff(out)
        self.assertEqual(plain, patch)
        # A broken library would make a parser startup observable as a warning.
        (self.data / "parser").mkdir()
        for suffix in ("so", "dylib"):
            (self.data / f"parser/rust.{suffix}").write_bytes(b"invalid")
        for env in (self.env, dict(self.env, KAKEHASHI_DATA_DIR=".")):
            self.assertEqual(self.cli("--color=never", data=patch, env=env), plain)
        self.assertFalse(any(self.cache.iterdir()))

    def test_pipe_alignment(self):
        # Compare every byte, including existing SGR, with regular-file output.
        patch = (FILES + b"@@ -1,4 +1,3 @@\n-orphan\n-let red = 1;\n-let blue = 2;\n-tail\n"
                 b"+let red = 3;\n+log();\n+let blue = 4;\n")
        for newline in (b"\n", b"\r\n"):
            data = patch.replace(b"\n", newline)
            with tempfile.TemporaryFile() as target:
                proc = subprocess.run([BIN, COLOR], input=data, stdout=target, stderr=subprocess.PIPE,
                                      env=self.env, cwd=self.root, check=True, timeout=6)
                self.assertEqual(proc.stderr, b"")
                target.seek(0)
                regular = target.read()
            self.assertEqual(SGR.sub(b"", regular), data)
            self.assertEqual(regular.count(b"\x1b[4m"), 4)
            rows = regular.split(newline)
            rows[3] = OLD + rows[3]
            rows[5] = b"\x1b[1Y" + rows[5]
            rows[7] = NEW + b"\x1b[1Y" + rows[7]
            rows[9] += END
            self.assertEqual(self.cli(COLOR, data=data), newline.join(rows))
            for mode in ("auto", "never"):
                self.assertEqual(self.cli("--color=" + mode, data=data), data)
            master, slave = pty.openpty()
            try:
                tty.setraw(slave)
                for mode in ("auto", "always"):
                    proc = subprocess.run([BIN, "--color=" + mode], input=data, stdout=slave,
                                          stderr=subprocess.PIPE, cwd=self.root, env=self.env,
                                          timeout=6, check=True)
                    self.assertEqual(proc.stderr, b"")
                    output = bytearray()
                    while len(output) < len(regular) or select.select([master], [], [], 0)[0]:
                        self.assertTrue(select.select([master], [], [], 1)[0])
                        output.extend(os.read(master, 4096))
                    self.assertEqual(output, regular)
            finally:
                os.close(master)
                os.close(slave)

    def test_pipe_leading_gap_and_restart(self):
        patch = (FILES + b"@@ -1,3 +1,15 @@\n-let x = 1;\n" + b"+log();\n" * 12 +
                 b"+let x = 2;\n context\n-let y = 3;\n+let y = 4;\n")
        out = self.cli(COLOR, data=patch)
        self.assertEqual(plain_diff(out), patch)
        self.assertEqual(SGR.sub(b"", out), patch.replace(b"-let x", OLD + b"\x1b[12Y-let x")
                         .replace(b"-let y", OLD + b"-let y").replace(b"+log", NEW + b"+log", 1)
                         .replace(b"+let y", NEW + b"+let y").replace(b"2;\n", b"2;" + END + b"\n")
                         .replace(b"4;\n", b"4;" + END + b"\n"))

    def test_no_pipe_alignment(self):
        for patch in (PAIR + NOTE, PAIR.replace(b"+foo", NOTE + b"+foo"),
                      HEADER + b"-abc\n+xyz\n", FILES + b"@@ -1 +0,0 @@\n-abc\n",
                      FILES + b"@@ -0,0 +1 @@\n+xyz\n", PAIR.replace(b"foo", b"x"*1025)):
            with self.subTest(patch=patch[:80]):
                out = self.cli(COLOR, data=patch)
                self.assertNotEqual(out, patch)
                self.assertEqual(SGR.sub(b"", out), patch)

    def test_ranges(self):
        valid = [
            b"@@ -0,0 +1 @@\n+a\n@@ -2,0 +4 @@\n+b\n",
            b"@@ -1 +0,0 @@\n-a\n@@ -4 +2,0 @@\n-b\n",
            b"@@ -1 +1 @@\n--- body\n+++ body\n",
            b"@@ -1 +1 @@\n-a\n" + NOTE + b"+b\n@@ -1,0 +2 @@\n+c\n",
            b"@@ -1,2 +1,2 @@\n-a\n+b\n c\n" + NOTE,
        ]
        for body in valid:
            with self.subTest(body=body):
                patch = FILES + body
                out = self.cli(COLOR, "-l", "diff", data=patch)
                self.assertNotEqual(out, patch)
                self.assertEqual(plain_diff(out), patch)

    def test_reject_whole_patch(self):
        change = b"@@ -1 +1 @@\n-a\n+b\n"
        for bad in [
            b"--- orphan\n", b"+++ orphan\n", NOTE, change,
            FILES + b"@@@ -1 -1 +1 @@@\n--a\n++b\n",
            FILES + b"@@ -0 +1 @@\n-a\n+b\n", FILES + b"@@ -1 +2 @@\n-a\n+b\n",
            FILES + b"@@ -1,99999999999999999999 +1 @@\n-a\n+b\n",
            FILES + b"@@ -18446744073709551615,2 +18446744073709551615 @@\n-a\n-b\n+c\n",
            FILES + change[:-1], FILES + change + b"+extra\n", FILES + change + change,
            FILES + b"@@ -3 +3 @@\n-a\n+b\n" + change,
            FILES + change + b"@@ -3 +4 @@\n-a\n+b\n",
            HEADER + FILES + b"@@ -2 +2 @@\n-a\n+b\n",
            HEADER + NOTE + b"-a\n+b\n", FILES + change + NOTE * 2,
            HEADER + b"-a\r\n" + NOTE + b"+b\n",
            FILES + change + NOTE + b"@@ -2 +2 @@\n-x\n+y\n",
            FILES + change + NOTE + b"@@ -3 +2,0 @@\n-x\n",
            FILES + b"@@ -1,2 +1 @@\n-a\n" + NOTE + b"-b\n+c\n",
        ]:
            with self.subTest(bad=bad):
                patch = PAIR + b"next file\n" + bad
                self.assertEqual(self.cli(COLOR, "-l", "diff", data=patch), patch)

    def stream(self, args, steps, *, terminal=False, **env):
        # Each small write is followed by a read while stdin is still open.
        if terminal:
            reader, writer = pty.openpty()
            tty.setraw(writer)
        else:
            reader, writer = os.pipe()
        try:
            with subprocess.Popen([BIN, *args], cwd=self.root, env=dict(self.env, **env),
                                  stdin=subprocess.PIPE, stdout=writer, stderr=subprocess.PIPE) as proc:
                try:
                    for chunk, expected in steps:
                        proc.stdin.write(chunk)
                        proc.stdin.flush()
                        seen = bytearray()
                        while len(seen) < len(expected):
                            self.assertTrue(select.select([reader], [], [], 2)[0], (args, chunk, seen))
                            seen.extend(os.read(reader, 4096))
                        self.assertEqual(seen, expected)
                        if not expected:
                            self.assertFalse(select.select([reader], [], [], .03)[0], chunk)
                    self.assertEqual(proc.communicate(timeout=3), (None, b""))
                    self.assertEqual(proc.returncode, 0)
                    self.assertFalse(select.select([reader], [], [], .1 if terminal else 0)[0])
                finally:
                    if proc.poll() is None:
                        proc.kill()
        finally:
            os.close(reader)
            os.close(writer)

    def test_stream_before_eof(self):
        raw = [(bytes([b]), bytes([b])) for b in b"\xf0\r\0\xff\x1b"]
        for args in [(), ("--color=auto",), ("--color=never", "-l", "diff")]:
            self.stream(args, raw)
        self.stream(("--color=never",), raw, terminal=True)
        for chunks in [[b"\x1b[31m123\n"], [b"a\xf0\x9f", b"\x9a\x80\r", b"\n\xe2\x80", b"\xae!"],
                       [b"x\r", b"Z"], [b"x\xe2", b"Z"]]:
            self.stream((COLOR,), [(c, b"") for c in chunks[:-1]] +
                        [(chunks[-1], escaped(b"".join(chunks))), (b"done\n", b"done\n")])

    def test_invalid_before_eof(self):
        for prefix, bad in [(b"", b"\x80"), (b"", b"\xc0"), (b"", b"\xf5"),
                            (b"\xe0", b"\x9f"), (b"\xed", b"\xa0"), (b"\xf0", b"\x8f"),
                            (b"\xf4", b"\x90"), (b"\xf0\x90", b"X")]:
            with self.subTest(prefix=prefix, bad=bad):
                self.stream((COLOR, "-l", "diff"), [
                    (PAIR + prefix, b""), (bad, PAIR + escaped(prefix + bad)),
                    (PAIR + b"\xe2\x80", PAIR), (b"\xae\r", b"\\u{202E}"), (b"\n", b"\r\n")])

    def test_terminal_controls(self):
        raw = b"\x1b[2J\0\xff\xc2\x9b\xe2\x80\xae"
        for env in (dict(NO_COLOR="0"), dict(NO_COLOR=os.fsdecode(b"\xff")), dict(TERM="dumb")):
            self.stream(("--color=auto", "-l", "diff"),
                        [(PAIR + b"\r", PAIR), (b"\n" + raw, b"\r\n" + escaped(raw))],
                        terminal=True, **env)
        for args in ((), (COLOR,)):
            self.stream(args, [(raw, escaped(raw))], terminal=True)

    def test_unsafe_and_over_limit(self):
        controls = "".join(map(chr, [0x61C, 0x200E, 0x200F, *range(0x202A, 0x202F),
                                     *range(0x2066, 0x206A)])).encode()
        for suffix in (controls, b"\x1b[31m", b"\r", b"\xc2\x9b", b"\xff", b"\0"):
            data = PAIR[:-1] + suffix + b"z\n"
            self.assertEqual(self.cli(COLOR, data=data), escaped(data))
            self.assertEqual(self.cli("--color=never", data=data), data)
        path = self.root / "large.diff"
        for at in (65534, 65535, LIMIT - 1, LIMIT):
            for tail in ("\u202e🍣".encode(), b"\r\n", b"\rX"):
                raw = PAIR[:-1].ljust(at) + tail + b"\n"
                path.write_bytes(raw)
                expected = escaped(raw)
                self.assertTrue(self.cli("--color=never", path) == raw)
                if at >= LIMIT - 1:
                    self.assertTrue(self.cli(COLOR, path) == expected)
                    self.assertTrue(self.cli("--color=never", data=raw) == raw)
        self.assertFalse(any(self.cache.iterdir()))

    def test_budgets(self):
        # The extra row disables pairing but preserves all input bytes.
        for n in (64, 65):
            patch = FILES + f"@@ -1,{n} +1,{n} @@\n".encode() + b"-x = 1\n" * n + b"+x = 2\n" * n
            out = self.cli(COLOR, data=patch)
            self.assertEqual(plain_diff(out), patch)
            self.assertEqual(out.count(OLD), int(n == 64))
            self.assertEqual(out.count(b"\x1b[4m"), n * 2 if n == 64 else 0)
        patch = FILES + b"".join(f"@@ -{i} +{i} @@\n-x = 1\n+x = 2\n".encode()
                                 for i in range(1, 1025))
        out = self.cli(COLOR, "-l", "diff", data=patch)
        self.assertEqual(plain_diff(out), patch)
        self.assertEqual(out.count(b"\x1b[32m+" + RESET), 1024)
        over = patch + b"@@ -1025 +1025 @@\n-x = 1\n+x = 2\n"
        self.assertEqual(self.cli(COLOR, "-l", "diff", data=over), over)


class Real(Fixture):
    def installed_data(self):
        if "KAKEHASHI_DATA_DIR" in self.env:
            return Path(self.env["KAKEHASHI_DATA_DIR"])
        base = Path.home() / ("Library/Application Support" if sys.platform == "darwin" else ".local/share")
        if sys.platform != "darwin" and os.path.isabs(self.env.get("XDG_DATA_HOME", "")):
            base = Path(self.env["XDG_DATA_HOME"])
        return base / "kakehashi"

    @unittest.skipUnless(sys.platform == "linux", "Linux XDG fallback")
    def test_relative_home(self):
        # A valid grammar under cwd would produce color if loaded.
        data = self.root / ".local/share/kakehashi"
        data.parent.mkdir(parents=True)
        data.symlink_to(self.installed_data(), target_is_directory=True)
        env = dict(self.env, HOME=".")
        env.pop("KAKEHASHI_DATA_DIR", None)
        env.pop("XDG_DATA_HOME", None)
        args = (COLOR, "-l", "rust")
        self.assertEqual(self.cli(*args, env=env, err=True), SAMPLE)
        self.assertFalse(any(self.cache.iterdir()))
        env["XDG_DATA_HOME"] = str(data.parent)
        self.assertEqual(self.cli(*args, env=env), HIGHLIGHTED)

    def test_query_failure(self):
        data = self.root / "grammars"
        query = data / "queries/rust/highlights.scm"
        query.parent.mkdir(parents=True)
        (data / "parser").symlink_to(self.installed_data() / "parser", target_is_directory=True)
        env = dict(self.env, KAKEHASHI_DATA_DIR=str(data))
        args = (COLOR, "-l", "rust")
        self.assertEqual(self.cli(*args, env=env), SAMPLE)
        for broken in ("(", "(not_a_node_xyz) @keyword"):
            query.write_text(broken)
            self.assertEqual(self.cli(*args, env=env, err=True), SAMPLE)
        query.write_text('(not_a_node_xyz) @keyword\n"let" @keyword\n')
        self.assertEqual(self.cli(*args, env=env), KEYWORD + b" x = 1;\n")

    def test_tty(self):
        master, slave = pty.openpty()
        try:
            tty.setraw(slave)
            for nc, term, expected in [("", "xterm", HIGHLIGHTED), ("1", "xterm", SAMPLE),
                                       ("", "dumb", SAMPLE)]:
                proc = subprocess.run([BIN, "-l", "rust"], input=SAMPLE, stdout=slave, stderr=subprocess.PIPE,
                                      env=dict(self.env, NO_COLOR=nc, TERM=term),
                                      cwd=self.root, timeout=6)
                self.assertEqual((proc.returncode, proc.stderr), (0, b""))
                self.assertTrue(select.select([master], [], [], 1)[0])
                self.assertEqual(os.read(master, 4096), expected)
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(self.cli(COLOR, "-l", "rust", env=dict(self.env, NO_COLOR="1", TERM="dumb")), HIGHLIGHTED)

    def test_files(self):
        name = "-test ✨#%.rs"
        (self.root / name).write_bytes(SAMPLE)
        self.assertEqual(self.cli(COLOR, "--", name, data=b"ignored"), HIGHLIGHTED)
        self.assertEqual(self.cli(COLOR, "--language", "rust"), HIGHLIGHTED)

    def test_per_file_highlighting(self):
        rust = self.root / "first.rs"
        python = self.root / "second.py"
        rust.write_bytes(SAMPLE.rstrip())
        python.write_bytes(b"def hi(): pass\n")
        first = self.cli(COLOR, "-l", "rust", rust)
        second = self.cli(COLOR, "-l", "python", python)
        self.assertIn(KEYWORD, first)
        self.assertIn(b"\x1b[35mdef", second)
        self.assertEqual(self.cli(COLOR, rust, "-", python, data=b" / "), first + b" / " + second)
        self.assertEqual(self.cli(COLOR, "-l", "plaintext", rust, python),
                         rust.read_bytes() + python.read_bytes())

    def test_detection(self):
        script = "#!/usr/bin/env python3\r\ndef hi(): pass\r\n"
        for filename, text, language in [
            (None, "\ufeff" + script, "python"),
            (None, "#!/usr/bin/env node\nconst pi = 3;\n", "javascript"),
            (None, "# -*- MaKeFiLe -*-\ntarget: dep\n", "make"),
            (None, "// -*- C++ -*-\nint x = 2;\n", "cpp"),
            (None, "Index: a.rs\n" + probe.PATCH, "diff"),
            (None, "1a2\n" + probe.PATCH, "diff"),
            (None, "\ufeff" + probe.PATCH, "diff"),
            (None, "--- %\n" + probe.PATCH, None),
            (None, "\n" + script, None),
            ("lib.d.ts", "type T = string;\n", "typescript"),
            ("Makefile", "target: dep\n", "make"),
            ("src.test.rs", script, "rust"),
            ("src.unknown", script, "python"),
        ]:
            with self.subTest(filename=filename, first=text.splitlines()[0]):
                args = []
                data = text.encode()
                if filename:
                    (self.root / filename).write_bytes(data)
                    args.append(filename)
                expected = data
                if language:
                    expected = self.cli(COLOR, "-l", language, data=data)
                    self.assertNotEqual(expected, data)
                self.assertEqual(self.cli(COLOR, *args, data=data), expected)

    def test_no_external_commands(self):
        executable, share = self.private_install()
        (share / "kakehashi.toml").write_text("[broken")
        (share / "libexec").mkdir()
        marker = self.root / "invoked"
        for directory in (self.root, share / "libexec"):
            for name in ("kakehashi", "biro-tokens"):
                trap = directory / name
                trap.write_text('#!/bin/sh\n: > "$TMPDIR/invoked"\nexit 1\n')
                trap.chmod(0o700)
        (self.root / "kakehashi.toml").write_text("[broken")
        self.assertEqual(self.cli(COLOR, "-l", "rust", binary=executable), HIGHLIGHTED)
        self.assertFalse(marker.exists())

    def test_limit(self):
        raw = b"//" + b"x" * (LIMIT - 2)
        self.assertTrue(self.cli(COLOR, "-l", "rust", data=raw+b"!") == raw+b"!")
        self.assertFalse(any(self.cache.iterdir()))
        self.assertTrue(self.cli(COLOR, "-l", "rust", data=raw) == b"\x1b[2m" + raw + RESET)

    def test_invalid_then_valid(self):
        (self.root / "ok.rs").write_bytes(SAMPLE)
        for tail in (b"\xff", b"\xe2\x80", b"\r", b"\xf0\x90\x80"):
            raw = SAMPLE + tail
            self.assertEqual(self.cli(COLOR, "-l", "rust", "ok.rs", "-", "ok.rs", data=raw),
                             HIGHLIGHTED + escaped(raw) + HIGHLIGHTED)

    def test_interrupt(self):
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            self.signal_analysis(sig)

    def test_deadline(self):
        self.signal_analysis(signal.SIGSTOP)

    def signal_analysis(self, sig):
        # Wait for a published query record to signal during analysis, after
        # the file has been read. A large parse leaves time for the signal.
        source = self.root / "many.rs"
        source.write_bytes(b"let x = 1; let y = 2;\n" * 40000)
        home = self.cache / sig.name
        home.mkdir(mode=0o700)
        with subprocess.Popen([BIN, COLOR, source], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, cwd=self.root,
                              env=dict(self.env, XDG_CACHE_HOME=str(home))) as proc:
            try:
                deadline = time.monotonic() + 5
                while not any((home / "biro/queries-v1").glob("?" * 64)):
                    self.assertIsNone(proc.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.001)
                proc.send_signal(sig)
                if sig == signal.SIGSTOP:
                    # Monotonic time includes a stopped process. Resume after
                    # the analysis budget has elapsed, irrespective of CPU speed.
                    time.sleep(3.2)
                    proc.send_signal(signal.SIGCONT)
                    out, err = proc.communicate(timeout=6)
                    self.assertTrue(out == source.read_bytes())
                    self.assertEqual(err, b"biro: highlighting unavailable\n")
                    self.assertEqual(proc.returncode, 0)
                    return
                self.assertEqual(proc.communicate(timeout=2), (b"", b""))
                self.assertEqual(proc.returncode, -sig)
            finally:
                if proc.poll() is None:
                    proc.kill()

    def test_pipe_rust_diff(self):
        patch = (b"diff --git a/src/lib.rs b/src/lib.rs\n--- a/src/lib.rs\n+++ b/src/lib.rs\n"
                 b"@@ -1,4 +1,5 @@\n fn main() {\n-    let red = 1;\n-    let blue = 2;\n"
                 b"+    let red = 3;\n+    log();\n+    let blue = 4;\n }\n")
        out = self.cli(COLOR, data=patch)
        self.assertEqual(plain_diff(out), patch)
        self.assertEqual(out.splitlines(keepends=True)[5:10], [
            OLD + b"\x1b[31m-" + RESET + b"    " + KEYWORD + b" red = \x1b[4;36m1" + RESET + b";\n",
            b"\x1b[1Y\x1b[31m-" + RESET + b"    " + KEYWORD + b" blue = \x1b[4;36m2" + RESET + b";\n",
            NEW + b"\x1b[32m+" + RESET + b"    " + KEYWORD + b" red = \x1b[4;36m3" + RESET + b";\n",
            b"\x1b[32m+" + RESET + b"    \x1b[34mlog" + RESET + b"();\n",
            b"\x1b[32m+" + RESET + b"    " + KEYWORD + b" blue = \x1b[4;36m4" + RESET + b";" + END + b"\n",
        ])

    def test_mixed_languages(self):
        colors = {"keyword": "35", "type.defaultLibrary": "1;34",
                  "function.defaultLibrary": "34", "function": "34"}
        patch = "".join(f"--- {name}\n+++ {name}\n@@ -1 +1 @@\n-{line}\n+{line}\n"
                        for name, line, *_ in probe.LANGUAGES).encode()
        out = self.cli(COLOR, data=patch)
        self.assertEqual(plain_diff(out), patch)
        lines = out.splitlines()
        for i, (name, _, kind, word) in enumerate(probe.LANGUAGES):
            with self.subTest(path=name):
                token = f"\x1b[{colors[kind]}m{word}\x1b[0m".encode()
                for n in (3, 4):
                    self.assertIn(token, lines[i * 5 + n])

    def test_fragment_thresholds(self):
        for count, size in [(63, 2047), (64, 2047), (63, 2048), (64, 2048)]:
            with self.subTest(regions=count, size=size):
                header = f"--- x.rs\n+++ y.rs\n@@ -0,0 +1,{count} @@\n".encode()
                patch = header + (b"+" + SAMPLE) * count
                patch = patch[:-1].ljust(size - 1) + b"\n"
                self.assertEqual(len(patch), size)
                out = self.cli(COLOR, "-l", "diff", data=patch)
                self.assertEqual(plain_diff(out), patch)
                self.assertEqual(out.count(KEYWORD), count)

    def test_nested_diff_blocks(self):
        patch = ("diff -u a.rs b.py\n" + probe.RENAME +
                 "diff -u a.zzz b.zzz\n" + probe.PATCH.replace(".rs", ".zzz") +
                 "diff -u a.rs b.rs\n" + probe.PATCH).encode()
        out = self.cli(COLOR, "-l", "diff", data=patch)
        self.assertEqual(plain_diff(out), patch)
        lines = out.splitlines()
        self.assertIn(KEYWORD, lines[4])
        self.assertIn(b"\x1b[35mdef" + RESET, lines[5])
        for n in (11, 12):
            self.assertNotIn(KEYWORD, lines[n])
        for n in (19, 20):
            self.assertIn(KEYWORD, lines[n])

    def test_projected_context(self):
        for files, delimiter, body, end, style, keyword in [
            (FILES, b"/*", b"let w = 1;", b"*/", b"\x1b[2m", KEYWORD),
            (FILES.replace(b".rs", b".py"), b'"""', b"def f(): pass", b'"""',
             b"\x1b[33m", b"\x1b[35mdef" + RESET),
        ]:
            for sign, header in [(b"-", b"@@ -1,3 +1 @@"), (b"+", b"@@ -1 +1,3 @@")]:
                patch = files + b"\n".join([header, sign + delimiter, b" " + body, sign + end, b""])
                out = self.cli(COLOR, "-l", "diff", data=patch)
                self.assertEqual(plain_diff(out), patch)
                block = style + body + RESET
                self.assertIn(keyword if sign == b"-" else block, out.splitlines()[4])
        comment = self.cli(COLOR, data=probe.COMMENT.encode())
        self.assertIn(b"\x1b[2mlet ", comment.splitlines()[4])
        self.assertIn(KEYWORD, comment.splitlines()[6])
        # No comment state can leak across the omitted lines or the next file.
        gap = self.cli(COLOR, data=(probe.GAP + probe.PATCH).encode())
        self.assertEqual(gap.count(KEYWORD), 5)

    def test_names_and_language_precedence(self):
        patch = (b'diff -u old new\n--- "a/old file.rs"\t2026-12-30\n'
                 b'+++ "b/new file.py"\t2026-12-31\n@@ -1 +1 @@\n-let x = 1;\n+def f(): pass\n')
        out = self.cli(COLOR, "-l", "diff", data=patch)
        self.assertIn(KEYWORD, out)
        self.assertIn(b"\x1b[35mdef" + RESET, out)
        self.assertEqual(plain_diff(out), patch)
        invalid = patch.replace(b'a/old file.rs"', b'a/old file.rs')
        out = self.cli(COLOR, "-l", "diff", data=invalid)
        self.assertNotIn(KEYWORD, out)
        self.assertIn(b"\x1b[31m-" + RESET, out)
        self.assertIn(b"\x1b[35mdef" + RESET, out)
        patch = probe.PATCH.encode()
        path = self.root / "source.rs"
        path.write_bytes(patch)
        rust = self.cli(COLOR, "-l", "rust", data=patch)
        self.assertNotIn(b"\x1b[31m-", rust)
        self.assertEqual(self.cli(COLOR, path), rust)
        self.assertEqual(self.cli(COLOR, "-l", "plaintext", path), patch)
        self.assertEqual(self.cli(COLOR, "-l", "diff", path),
                         self.cli(COLOR, "-l", "diff", data=patch))
        self.assertIn(b"\x1b[31m-", self.cli(COLOR, "-l", "diff", path))

    def test_preserve_diff_bytes(self):
        patch = HEADER + b"-\tlet x = 1;\n+        let x = 1;\n"
        for raw in [patch, patch.replace(b"\n", b"\r\n"), patch + NOTE,
                    patch.replace(b"x", b"x\x1b[31m"), patch.replace(b"x", b"x\xff")]:
            expected = escaped(raw)
            self.assertEqual(self.cli("--color=never", data=raw), raw)
            out = self.cli(COLOR, "-l", "diff", data=raw)
            self.assertEqual(plain_diff(out), expected)
            self.assertEqual(out.count(b"\r\n"), raw.count(b"\r\n"))
            if raw == patch:
                self.assertEqual(out.count(KEYWORD), 2)
                self.assertIn(b"\x1b[4m\t" + RESET, out)

    def test_ordinary_grapheme(self):
        keycap = "1️⃣".encode()
        data = b"let x = " + keycap + b";\n"
        out = self.cli(COLOR, "-l", "rust", data=data)
        self.assertEqual(SGR.sub(b"", out), data)
        self.assertIn(KEYWORD, out)
        self.assertIn(keycap, out)

    def test_grapheme_edits(self):
        patch = HEADER + ('-let s = "🍣"; let e\u0301x = 1;\n'
                          '+let s = "🍣"; let e\u0300x = 2;\n').encode()
        out = self.cli(COLOR, data=patch)
        self.assertEqual(plain_diff(out), patch)
        self.assertEqual(out.count(KEYWORD), 4)
        for accent in ("\u0301", "\u0300"):
            self.assertIn(b"\x1b[4me" + accent.encode() + RESET + b"x", out)
        for digit in (b"1", b"2"):
            self.assertIn(b"\x1b[4;36m" + digit + RESET, out)
        patch = HEADER + '-let a = "👩‍🔧";\n+let a = "👩‍🎨";\n'.encode()
        out = self.cli(COLOR, data=patch)
        for emoji in ("👩‍🔧", "👩‍🎨"):
            self.assertIn(b"\x1b[4;33m" + emoji.encode() + RESET, out)
        self.assertEqual(plain_diff(out), patch)

    def test_theme(self):
        config = Path(self.env["XDG_CONFIG_HOME"]) / "tree-sitter/config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"theme":{"diff":99,"diff.plus":{"color":"#FF0099",'
                          '"bold":true,"italic":true},"keyword":{"color":"cyan","underline":true}}}')
        config.chmod(0o600)
        patch = probe.PATCH.encode()
        out = self.cli(COLOR, data=patch)
        self.assertEqual(plain_diff(out), patch)
        self.assertTrue(out.startswith(FILES))
        for token in (b"\x1b[38;5;99m-", b"\x1b[1;3;38;2;255;0;153m+",
                      b"\x1b[4;36mlet", b"\x1b[4;36m1", b"\x1b[4;36m2"):
            self.assertIn(token + RESET, out)
        args = (COLOR, "-l", "rust")
        self.assertIn(b"\x1b[4;36mlet" + RESET, self.cli(*args))
        config.chmod(0o666)
        self.assertEqual(self.cli(*args), HIGHLIGHTED)
        config.chmod(0o600)
        for bad in ('{"theme":{"keyword":"\\u001b[31m"}}', '{"theme":{"keyword":256}}',
                    '{"theme":{"keyword":"red"}}' + " " * (256 * 1024), "{"):
            config.write_text(bad)
            self.assertEqual(self.cli(*args), HIGHLIGHTED)

    def test_diff_without_diff_parser(self):
        data = self.root / "rust only"
        data.mkdir()
        for folder in ("parser", "queries"):
            (data / folder).mkdir()
            for path in (self.installed_data() / folder).glob("rust*"):
                (data / folder / path.name).symlink_to(path, target_is_directory=path.is_dir())
        env = dict(self.env, KAKEHASHI_DATA_DIR=str(data))
        out = self.cli(COLOR, data=probe.MIXED.encode(), env=env)
        self.assertEqual(out.count(KEYWORD), 2)
        self.assertEqual(out.count(b"\x1b[32m+" + RESET), 2)
        self.assertNotIn(b"\x1b[35mdef", out)
        self.assertEqual(plain_diff(out), probe.MIXED.encode())
        # A later parser failure must discard the earlier complete result.
        for suffix in ("so", "dylib"):
            (data / "parser" / f"python.{suffix}").write_bytes(b"invalid")
        patch = probe.MIXED.encode()
        self.assertEqual(self.cli(COLOR, data=patch, env=env, err=True), patch)

    def test_real(self):
        for text, args, needles in [
            ('fn f() { let s = "🍣"; let n = 1; }\r\nlet n = 2;\r\n', ["-l", "rust"],
             [b"\x1b[33m" + '"🍣"'.encode() + RESET, KEYWORD + b" n = \x1b[36m1",
              b"\r\n" + KEYWORD + b" n = \x1b[36m2"]),
            (probe.PATCH, [], [b"\x1b[31m-", b"\x1b[32m+", b"\x1b[35mlet"]),
            (probe.MIXED, ["-l", "diff"], [b"\x1b[35mlet", b"\x1b[35mdef"]),
            (probe.RENAME, ["-l", "diff"], [b"\x1b[35mlet", b"\x1b[35mdef"]),
            ('fn f() { let s = "🍣"; let n = 1; }', ["-l", "rust"], [b"\x1b[36m1"]),
            ("#!/usr/bin/env python3\ndef hi(): pass\n", [], [b"\x1b[35mdef"]),
            (probe.PATCH.replace(".rs", ".zzz"), ["-l", "diff"], [b"\x1b[32m+" + RESET + b"    let"]),
        ]:
            out = self.cli(COLOR, *args, data=text.encode())
            self.assertEqual((plain_diff(out) if text.startswith("--- ") else SGR.sub(b"", out)), text.encode())
            for token in needles:
                self.assertIn(token, out)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", action="store_true", help="exercise installed grammars")
    parser.add_argument("binary", nargs="?", default=BIN, type=Path)
    args = parser.parse_args()
    BIN = args.binary.resolve(strict=True)
    suite = Real if args.real else CLI
    unittest.main(argv=sys.argv[:1], defaultTest=suite.__name__, verbosity=2)
