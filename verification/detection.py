"""Black-box content detection checks with optional installed TOML and JSON grammars."""
from pathlib import Path
import sys
import unittest

import cli
from cli import COLOR
from controls import plain_diff

SOURCES = {
    "toml": b'[[tools."github:gw31415/biro"]]\nversion = "0.1.0"\n',
    "json": b'{\n  "name": "biro",\n  "version": "0.1.0"\n}\n',
}


def patch(source, suffix=b""):
    rows = source.splitlines(keepends=True)
    header = b"--- old%s\n+++ new%s\n@@ -1,%d +1,%d @@\n" % (
        suffix, suffix, len(rows), len(rows))
    return header + b"".join(
        b"-" + row + b"+" + row.replace(b"0.1.0", b"0.2.0")
        if b"0.1.0" in row else b" " + row for row in rows)


class Detection(cli.Fixture):
    def require(self, language):
        parser = cli.Real.installed_data(self) / "parser"
        if not any((parser / (language + ext)).is_file() for ext in (".so", ".dylib")):
            self.skipTest(f"Missing {language} grammar in {parser}")

    def test_documents(self):
        path = self.root / "input.unknown"
        for language, source in SOURCES.items():
            with self.subTest(language=language):
                self.require(language)
                path.write_bytes(source)
                expected = self.cli(COLOR, "-l", language, data=source)
                self.assertNotEqual(expected, source)
                self.assertEqual(plain_diff(expected), source)
                self.assertEqual(self.cli(COLOR, data=source), expected)
                self.assertEqual(self.cli(COLOR, path, data=b""), expected)
                self.assertEqual(self.cli(COLOR, "-l", "plaintext", path), source)

    def test_diffs(self):
        for language, source in SOURCES.items():
            with self.subTest(language=language):
                self.require(language)
                known = self.cli(COLOR, data=patch(source, b"." + language.encode()))
                body = known.split(b"\n", 2)[2]
                self.assertIn(b"\x1b[33m", body)
                for suffix in (b"", b".unknown"):
                    data = patch(source, suffix)
                    output = self.cli(COLOR, data=data)
                    self.assertEqual(plain_diff(output), data)
                    self.assertEqual(output.split(b"\n", 2)[2], body)
                    self.assertEqual(self.cli(COLOR, "-l", "plaintext", data=data), data)

    def test_renamed_diff(self):
        path = self.root / "changes.unknown"
        data = patch(SOURCES["toml"])
        path.write_bytes(data)
        expected = self.cli(COLOR, "-l", "diff", path)
        self.assertNotEqual(expected, data)
        self.assertEqual(plain_diff(expected), data)
        self.assertEqual(self.cli(COLOR, path), expected)

    def test_utf8_boundary(self):
        self.require("json")
        # The first byte of a three-byte character ends the 8 KiB prefix.
        data = b'{"name":"'.ljust(8191, b"x") + "猫".encode() + b'"}\n'
        expected = self.cli(COLOR, "-l", "json", data=data)
        self.assertNotEqual(expected, data)
        self.assertEqual(plain_diff(expected), data)
        self.assertEqual(self.cli(COLOR, data=data), expected)

    def test_ambiguous_or_malformed(self):
        for source in (b"x = 1\n", b"[info]\n", b'[[tools."biro"]]\n',
                       b'[package]\nname = "biro"\nversion = [1, 2\n',
                       b'{"name": "biro", broken}\n', b'Example: {"name":"biro"}\n'):
            with self.subTest(source=source):
                self.assertEqual(self.cli(COLOR, data=source), source)

    def test_missing_assets(self):
        self.env["KAKEHASHI_DATA_DIR"] = str(self.root / "absent")
        for source in SOURCES.values():
            self.assertEqual(self.cli(COLOR, data=source), source)
            data = patch(source)
            self.assertEqual(plain_diff(self.cli(COLOR, data=data)), data)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        cli.BIN = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main(verbosity=2)
