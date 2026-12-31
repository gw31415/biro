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
HIGHLIGHTED = KEYWORD + b" x = \x1b[36m1\x1b[0m;\n"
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


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.cache = self.root / "cache"
        self.cache.mkdir(mode=0o700)
        self.env = dict(os.environ, TERM="xterm", NO_COLOR="", TMPDIR=str(self.root),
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
        shutil.copy2(BIN.parents[1] / "share/biro/kakehashi.toml", share)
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
        for args in [("-q",), ("a", "b"), ("--language",), ("-l", ".."),
                     ("-l", "a/b"), ("--help", "-"), ("-l", "x", "-l", "y"),
                     ("--color=nope",), ("--color=never", COLOR)]:
            self.assertEqual(self.cli(*args, code=2, err=True), b"")
        self.assertEqual(self.cli("missing", code=1, err=True), b"")
        self.assertEqual(self.cli("-"), SAMPLE)
        self.assertEqual(self.cli("--color=never"), SAMPLE)
        self.assertEqual(self.cli(COLOR, data=b""), b"")
        self.assertFalse(any(self.cache.iterdir()))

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
            self.assertEqual(self.cli(*args, binary=executable, err=True), SAMPLE)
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
            for mode in (COLOR, "--color=never"):
                self.assertTrue(self.cli(mode, data=raw) == escaped(raw), (mode, raw[:40]))
        for at in [65533, 65534, 65535, LIMIT - 1, LIMIT]:
            raw = b"a" * at + "🍣\r\n".encode() + b"\xff"
            self.assertTrue(self.cli(COLOR, data=raw) == raw[:-1] + b"\\xFF")
            self.assertTrue(self.cli("--color=never", data=raw) == raw[:-1] + b"\\xFF")
        self.assertFalse(any(self.cache.iterdir()))

    def test_output_error(self):
        if not Path("/dev/full").exists():
            self.skipTest("no /dev/full")
        with open("/dev/full", "wb") as sink:
            proc = subprocess.run([BIN], input=SAMPLE, stdout=sink, stderr=subprocess.PIPE,
                                  env=self.env, timeout=4)
            self.assertEqual(proc.returncode, 1)
            self.assertTrue(proc.stderr)

    def test_pipe_closed(self):
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        try:
            p = subprocess.run([BIN], input=b"line\n"*50000, stdout=write_fd,
                               stderr=subprocess.PIPE, env=self.env, timeout=4)
            self.assertEqual((p.returncode, p.stderr), (0, b""))
        finally:
            os.close(write_fd)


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
                import select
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
            ("src.unknown", script, None),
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

    def test_interrupt(self):
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            self.signal_analysis(sig)

    def test_deadline(self):
        self.signal_analysis(signal.SIGSTOP)

    def signal_analysis(self, sig):
        # Wait for a published query record to signal during analysis, after
        # the file has been read. A large parse leaves time for the signal.
        source = self.root / "many.rs"
        source.write_bytes(b"let x = 1;\n" * 80000)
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

    def test_injections(self):
        colors = {"keyword": "35", "type.defaultLibrary": "1;34",
                  "function.defaultLibrary": "34", "function": "34"}
        patch = "".join(f"--- {name}\n+++ {name}\n@@ -1 +1 @@\n-{line}\n+{line}\n"
                        for name, line, *_ in probe.LANGUAGES).encode()
        out = self.cli(COLOR, data=patch)
        self.assertEqual(SGR.sub(b"", out), patch)
        lines = out.splitlines()
        for i, (name, _, kind, word) in enumerate(probe.LANGUAGES):
            with self.subTest(path=name):
                token = f"\x1b[{colors[kind]}m{word}\x1b[0m".encode()
                for n in (3, 4):
                    self.assertIn(token, lines[i * 5 + n])

    def test_injection_thresholds(self):
        for count, size in [(63, 2047), (64, 2047), (63, 2048), (64, 2048)]:
            with self.subTest(regions=count, size=size):
                header = f"--- x.rs\n+++ y.rs\n@@ -0,0 +1,{count} @@\n".encode()
                patch = header + (b"+" + SAMPLE) * count
                patch = patch[:-1].ljust(size - 1) + b"\n"
                self.assertEqual(len(patch), size)
                out = self.cli(COLOR, "-l", "diff", data=patch)
                self.assertEqual(SGR.sub(b"", out), patch)
                self.assertEqual(out.count(KEYWORD), count)

    def test_nested_diff_blocks(self):
        patch = ("diff -u a.rs b.py\n" + probe.RENAME +
                 "diff -u a.zzz b.zzz\n" + probe.PATCH.replace(".rs", ".zzz") +
                 "diff -u a.rs b.rs\n" + probe.PATCH).encode()
        out = self.cli(COLOR, "-l", "diff", data=patch)
        self.assertEqual(SGR.sub(b"", out), patch)
        lines = out.splitlines()
        self.assertIn(KEYWORD, lines[4])
        self.assertIn(b"\x1b[35mdef" + RESET, lines[5])
        for n in (11, 12):
            self.assertNotIn(KEYWORD, lines[n])
        for n in (19, 20):
            self.assertIn(KEYWORD, lines[n])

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
            (probe.PATCH.replace(".rs", ".zzz"), ["-l", "diff"], [b"\x1b[32m+    let"]),
        ]:
            out = self.cli(COLOR, *args, data=text.encode())
            self.assertEqual(SGR.sub(b"", out), text.encode())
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
