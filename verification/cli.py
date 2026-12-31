"""Black-box tests for the built Blood executable. No third-party Python modules."""
import os
from pathlib import Path
import pty
import random
import re
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import tty
import unittest

import probe

HERE = Path(__file__).resolve().parent
BIN = HERE.parent / "build/bin/biro"
COLOR = "--color=always"
SGR = re.compile(rb"\x1b\[[0-9;]+m")
RESET = b"\x1b[0m"
SAMPLE = b"let x = 1;\n"
KEYWORD = b"\x1b[35mlet" + RESET
HIGHLIGHTED = KEYWORD + SAMPLE[3:]
LIMIT = 1 << 20


def escaped(raw):
    text = raw.decode("utf-8", "surrogateescape")
    out = bytearray()
    for i, ch in enumerate(text):
        n = ord(ch)
        if ch in "\t\n" or (ch == "\r" and text[i+1:i+2] == "\n"):
            out.append(n)
        elif n < 32 or n == 127 or 0xDC80 <= n <= 0xDCFF:
            out.extend(f"\\x{n & 255:02X}".encode())
        elif 128 <= n <= 159:
            out.extend(f"\\u{{{n:02X}}}".encode())
        else:
            out.extend(ch.encode())
    return bytes(out)


class CLI(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = dict(os.environ, TERM="xterm", NO_COLOR="", TMPDIR=str(self.root))
        self.log = self.root / "trace"
        self.fake = self.root / "kakehashi"
        self.fake.write_bytes(f"#!{sys.executable}\n".encode() + (HERE / "fake_server.py").read_bytes())
        self.fake.chmod(0o700)
        self.env.update(PATH=str(self.root), FAKE_LOG=str(self.log), FAKE_MODE="ok")

    def cli(self, *args, data=SAMPLE, code=0, mode="ok", err=False, env=None, binary=BIN):
        proc = subprocess.run([binary, *args], cwd=self.root, input=data,
                              env=dict(self.env, FAKE_MODE=mode) if env is None else env,
                              capture_output=True, timeout=6)
        self.assertEqual(proc.returncode, code, (args, mode, proc.stderr[:500]))
        self.assertEqual(bool(proc.stderr), err, (args, mode, proc.stderr[:500]))
        self.assertNotIn(b"peer stderr", proc.stderr)
        return proc.stdout

    def test_options(self):
        self.assertIn(b"--color", self.cli("-h"))
        self.assertEqual(self.cli("--help"), self.cli("-h"))
        for args in [("-q",), ("a", "b"), ("--language",), ("-l", ".."),
                     ("-l", "a/b"), ("--help", "-"), ("-l", "x", "-l", "y"),
                     ("--color=nope",), ("--color=never", COLOR)]:
            self.assertEqual(self.cli(*args, code=2, err=True), b"")
        self.assertEqual(self.cli("missing", code=1, err=True), b"")
        self.assertEqual(self.cli("-"), SAMPLE)
        self.assertEqual(self.cli("--color=never"), SAMPLE)
        self.assertEqual(self.cli(COLOR, data=b""), b"")
        self.assertFalse(self.log.exists())

    def test_tty(self):
        master, slave = pty.openpty()
        try:
            tty.setraw(slave)
            for nc, term, expected in [("", "xterm", HIGHLIGHTED), ("1", "xterm", SAMPLE),
                                       ("", "dumb", SAMPLE)]:
                proc = subprocess.run([BIN], input=SAMPLE, stdout=slave, stderr=subprocess.PIPE,
                                      env=dict(self.env, NO_COLOR=nc, TERM=term),
                                      cwd=self.root, timeout=6)
                self.assertEqual((proc.returncode, proc.stderr), (0, b""))
                import select
                self.assertTrue(select.select([master], [], [], 1)[0])
                self.assertEqual(os.read(master, 4096), expected)
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(self.cli(COLOR, env=dict(self.env, NO_COLOR="1", TERM="dumb")), HIGHLIGHTED)
        self.assertEqual(self.log.read_text().count("initialize\n"), 2)

    def test_files(self):
        name = "-test ✨#%.rs"
        (self.root / name).write_bytes(SAMPLE)
        self.assertEqual(self.cli(COLOR, "--", name, data=b"ignored"), HIGHLIGHTED)
        log = self.log.read_text()
        self.assertIn("file " + name + "\n", log)
        self.assertIn("lang plaintext\n", log)
        self.assertIn("done\n", log)
        self.assertEqual(self.cli(COLOR, "--language", "rust"), HIGHLIGHTED)
        self.assertIn("lang rust\n", self.log.read_text())

    def private_install(self):
        prefix = self.root / "local install"
        executable = prefix / "bin/biro"
        executable.parent.mkdir(parents=True)
        shutil.copy2(BIN, executable)
        share = prefix / "share/biro"
        private = share / "libexec/kakehashi"
        private.parent.mkdir(parents=True)
        shutil.copy2(BIN.parents[1] / "share/biro/kakehashi.toml", share)
        shutil.copy2(self.fake, private)
        return executable, private

    def test_private_server(self):
        executable, private = self.private_install()
        self.fake.write_text("#!/bin/sh\necho path-used >> \"$FAKE_LOG\"\nexit 3\n")
        self.assertEqual(self.cli(COLOR, binary=executable), HIGHLIGHTED)
        self.assertNotIn("path-used", self.log.read_text())
        self.log.unlink()
        private.chmod(0o600)
        self.assertEqual(self.cli(COLOR, binary=executable, err=True), SAMPLE)
        self.assertFalse(self.log.exists())
        shutil.copy2(private, self.fake)
        self.fake.chmod(0o700)
        private.unlink()
        self.assertEqual(self.cli(COLOR, binary=executable), HIGHLIGHTED)

    def test_private_native(self):
        executable, server = self.private_install()
        helper = server.with_name("biro-tokens")
        helper.write_text(f"#!{sys.executable}\n" + r'''
import os, sys, time
from pathlib import Path
mode = os.environ["FAKE_MODE"]
assert sys.argv[1:] == [str(Path(__file__).resolve().parents[1] / "kakehashi.toml"),
                        "rust", "input #%.rs"]
assert sys.stdin.buffer.read() == "let 🍣\r\n".encode()
with open(os.environ["FAKE_LOG"], "a") as log:
    print("pid", os.getpid(), file=log)
    print("cwd", Path.cwd(), file=log)
    print("native", mode, file=log)
print("peer stderr", file=sys.stderr)
print('[["keyword"],[],{"data":[0,0,3,0,0]}]', flush=True)
if mode == "nonzero":
    sys.exit(1)
if mode == "extra":
    print("null")
if mode == "oversize":
    print(" " * (8 << 20))
if mode == "linger":
    os.close(1)
    time.sleep(12)
''')
        helper.chmod(0o700)
        source = self.root / "input #%.rs"
        raw = "let 🍣\r\n".encode()
        source.write_bytes(raw)
        args = (COLOR, "-l", "rust", str(source))
        for mode in ("ok", "nonzero", "extra", "oversize", "linger"):
            with self.subTest(mode=mode):
                self.log.write_text("")
                out = self.cli(*args, mode=mode, binary=executable, err=mode != "ok")
                self.assertEqual(out, KEYWORD + raw[3:] if mode == "ok" else raw)
                self.assertIn("native " + mode, self.log.read_text())
                self.assertNotIn("initialize", self.log.read_text())
                self.assert_clean()
        self.log.unlink()
        helper.chmod(0o600)
        self.assertEqual(self.cli(*args, binary=executable, err=True), raw)
        self.assertFalse(self.log.exists())

    def test_bytes(self):
        noisy = random.Random(42).randbytes(200000)
        tests = [noisy, bytes(range(256)), b"\r\n\t\x1b[0m\0\r\x7f\xc2\x9b",
                 b"\xe2\x82\xac\xf0\x80\x80", b"\xed\xa0\x80", b"x\x1b]0;hidden\x07"]
        for raw in tests:
            for mode in (COLOR, "--color=never"):
                self.assertTrue(self.cli(mode, data=raw) == escaped(raw), (mode, raw[:40]))
        for at in [65533, 65534, 65535, LIMIT - 1, LIMIT]:
            raw = b"a" * at + "🍣\r\n".encode() + b"\xff"
            self.assertTrue(self.cli(COLOR, data=raw) == raw[:-1] + b"\\xFF")
            self.assertTrue(self.cli("--color=never", data=raw) == raw[:-1] + b"\\xFF")
        self.assertFalse(self.log.exists())

    def test_limit(self):
        raw = b"let" + b"x" * (LIMIT - 3)
        self.assertTrue(self.cli(COLOR, data=raw+b"!") == raw+b"!")
        self.assertFalse(self.log.exists())
        self.assertTrue(self.cli(COLOR, data=raw) == KEYWORD + raw[3:])
        self.assertIn(f"size {LIMIT}\n", self.log.read_text())

    def test_protocol(self):
        for mode in ["ok", "split", "rpc", "retry", "shutdown", "exit"]:
            with self.subTest(mode=mode):
                t = time.monotonic()
                self.assertEqual(self.cli(COLOR, mode=mode), HIGHLIGHTED)
                self.assertLess(time.monotonic() - t, 2)
        log = self.log.read_text()
        self.assertEqual(log.count("textDocument/didOpen"), 6)
        self.assertEqual(log.count("textDocument/semanticTokens/full"), 7)
        self.assertIn("reply a -32601", log)
        self.assertEqual(self.cli(COLOR, mode="null"), SAMPLE)

    def test_unicode_and_legend(self):
        data = "🍣 let\r\n2".encode()
        self.assertEqual(self.cli(COLOR, data=data, mode="unicode"),
                         "🍣 ".encode() + b"\x1b[35mlet\x1b[0m\r\n\x1b[36m2\x1b[0m")
        self.assertEqual(self.cli(COLOR, data=data, mode="surrogate", err=True), data)
        self.assertEqual(self.cli(COLOR, data=b"-a\n+b", mode="modifier"),
                         b"\x1b[31m-\x1b[0ma\n\x1b[32m+\x1b[0mb")

    def test_invalid_server(self):
        for mode in ["version", "encoding", "config", "duplicate", "oversize", "broken",
                     "ambiguous", "header"]:
            with self.subTest(mode=mode):
                self.assertEqual(self.cli(COLOR, mode=mode, err=True), SAMPLE)
        self.assertNotIn("textDocument/didOpen", self.log.read_text())
        self.assertEqual(self.cli(COLOR, mode="bad", err=True), SAMPLE)
        self.assertEqual(self.cli(COLOR, err=True, env=dict(self.env, PATH=".")), SAMPLE)
        self.assertEqual(self.cli(COLOR, err=True, env=dict(self.env, KAKEHASHI_DATA_DIR=".")), SAMPLE)
        self.assertEqual(self.log.read_text().count("textDocument/didOpen"), 1)

        bad = dict(self.env, KAKEHASHI_DATA_DIR=os.fsdecode(b"/bad\xff"))
        self.assertEqual(self.cli(COLOR, err=True, env=bad), SAMPLE)
        self.assertEqual(self.cli(COLOR, mode="future", err=True), SAMPLE)

    def test_interrupt(self):
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=sig):
                self.log.write_text("")
                with subprocess.Popen([BIN, COLOR], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, cwd=self.root,
                                      env=dict(self.env, FAKE_MODE="stall")) as proc:
                    proc.stdin.write(SAMPLE)
                    proc.stdin.close()
                    proc.stdin = None
                    deadline = time.monotonic() + 2
                    while "cwd " not in self.log.read_text():
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(.005)
                    proc.send_signal(sig)
                    self.assertEqual(proc.communicate(timeout=2), (b"", b""))
                    self.assertEqual(proc.returncode, 128 + sig)
                self.assert_clean()

    def test_output_error(self):
        if not Path("/dev/full").exists():
            self.skipTest("no /dev/full")
        with open("/dev/full", "wb") as sink:
            proc = subprocess.run([BIN], input=SAMPLE, stdout=sink, stderr=subprocess.PIPE,
                                  env=self.env, timeout=4)
            self.assertEqual(proc.returncode, 1)
            self.assertTrue(proc.stderr)

    def test_deadlines(self):
        for mode in ("stall", "flood"):
            started = time.monotonic()
            self.assertEqual(self.cli(COLOR, mode=mode, err=True), SAMPLE)
            self.assertLess(time.monotonic() - started, 5)
        self.assert_clean()

    def assert_clean(self):
        for line in self.log.read_text().splitlines():
            if line.startswith("pid "):
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(line.split()[1]), 0)
            if line.startswith("cwd "):
                self.assertFalse(Path(line[4:]).exists())

    def test_pipe_closed(self):
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        try:
            p = subprocess.run([BIN], input=b"line\n"*50000, stdout=write_fd,
                               stderr=subprocess.PIPE, env=self.env, timeout=4)
            self.assertEqual((p.returncode, p.stderr), (0, b""))
        finally:
            os.close(write_fd)


class Real(unittest.TestCase):
    def test_injections(self):
        colors = {"keyword": "35", "type.defaultLibrary": "1;34",
                  "function.defaultLibrary": "34", "function": "34"}
        patch = "".join(f"--- {name}\n+++ {name}\n@@ -1 +1 @@\n-{line}\n+{line}\n"
                        for name, line, *_ in probe.LANGUAGES).encode()
        out = subprocess.run([BIN, COLOR], input=patch, capture_output=True, timeout=6)
        self.assertEqual((out.returncode, out.stderr), (0, b""))
        self.assertEqual(SGR.sub(b"", out.stdout), patch)
        lines = out.stdout.splitlines()
        for i, (name, _, kind, word) in enumerate(probe.LANGUAGES):
            with self.subTest(path=name):
                token = f"\x1b[{colors[kind]}m{word}\x1b[0m".encode()
                for n in (3, 4):
                    self.assertIn(token, lines[i * 5 + n])

    def test_real(self):
        for text, args, needles in [
            (probe.PATCH, [], [b"\x1b[31m-", b"\x1b[32m+", b"\x1b[35mlet"]),
            (probe.MIXED, ["-l", "diff"], [b"\x1b[35mlet", b"\x1b[35mdef"]),
            (probe.RENAME, ["-l", "diff"], [b"\x1b[35mlet", b"\x1b[35mdef"]),
            ('fn f() { let s = "🍣"; let n = 1; }', ["-l", "rust"], [b"\x1b[36m1"]),
            ("#!/usr/bin/env python3\ndef hi(): pass\n", [], [b"\x1b[35mdef"]),
            (probe.PATCH.replace(".rs", ".zzz"), ["-l", "diff"], [b"\x1b[32m+    let"]),
        ]:
            out = subprocess.run([BIN, COLOR, *args], input=text.encode(), capture_output=True, timeout=6)
            self.assertEqual((out.returncode, out.stderr), (0, b""))
            self.assertEqual(SGR.sub(b"", out.stdout), text.encode())
            for token in needles:
                self.assertIn(token, out.stdout)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--real":
        BIN = Path(sys.argv.pop()).resolve(strict=True)
    suite = Real if sys.argv[1:] == ["--real"] else CLI
    unittest.main(argv=sys.argv[:1], defaultTest=suite.__name__, verbosity=2)
