"""Test the CLI's asset boundaries with a real parser and isolated files."""
import os
import unittest

import cli
from cli import COLOR, KEYWORD, SAMPLE

RULE = '"let" @keyword\n'
COLORED = KEYWORD + b" x = 1;\n"


class AssetSafety(cli.Fixture):
    def setUp(self):
        super().setUp()
        parser = cli.Real.installed_data(self) / "parser"
        rust = next((p for p in (parser / "rust.so", parser / "rust.dylib") if p.is_file()), None)
        if rust is None:
            self.skipTest(f"Missing Rust grammar in {parser}")
        self.env.update(HOME=str(self.root), KAKEHASHI_DATA_DIR=str(self.root / "empty"))
        self.config = self.root / "config/kakehashi"
        self.entry = self.config / "kakehashi.toml"
        self.parsers = self.config / "parser"
        self.parsers.mkdir(parents=True)
        (self.parsers / "rust.so").symlink_to(rust)
        self.entry.write_text('searchPaths = ["."]\n')
        self.host = self.query("rust")
        self.host.write_text(RULE)

    def query(self, name):
        path = self.config / "queries" / name / "highlights.scm"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def render(self, expected=COLORED, *, error=False):
        out = self.cli(COLOR, "-l", "rust", err=error)
        self.assertEqual(out, expected)

    def test_unused_implicit_bindings(self):
        self.host.with_name("bindings.scm").write_text("(")
        self.render()

    def test_unused_explicit_bindings(self):
        self.host.with_name("bindings.scm").write_text("(")
        (self.config / "bindings.scm").write_text(RULE)
        header = 'searchPaths = ["."]\n[languages.rust]\n'
        bindings = ('{ path = "queries/rust/bindings.scm" }, '
                    '{ path = "missing.scm", kind = "bindings" }')
        highlights = '{ path = "bindings.scm", kind = "highlights" }'
        self.entry.write_text(header + f"queries = [{bindings}, {highlights}]\n")
        self.render()
        # An explicit list still suppresses search-path defaults when filtered.
        self.entry.write_text(header + f"queries = [{bindings}]\n")
        self.render(SAMPLE)

    def test_parser_search_order(self):
        other = self.config / "other/parser"
        other.mkdir(parents=True)
        self.entry.write_text('searchPaths = ["other", "."]\n')
        self.render()
        (other / "rust.so").symlink_to("absent")
        self.render(SAMPLE, error=True)
        self.entry.write_text('searchPaths = [".", "other"]\n')
        self.render()

    def test_missing_and_broken_guest(self):
        self.host.with_name("injections.scm").write_text(
            '(("let") @injection.content (#set! injection.language "missingguest"))\n')
        self.render()
        guest = self.parsers / "missingguest.so"
        guest.symlink_to("absent")
        self.render(SAMPLE, error=True)
        guest.unlink()
        os.mkfifo(guest)
        self.render(SAMPLE, error=True)

    def test_long_guest_name(self):
        name = "x" * 300
        self.host.with_name("injections.scm").write_text(
            f'(("let") @injection.content (#set! injection.language "{name}"))\n')
        self.render()
        self.entry.write_text(f'searchPaths = ["."]\n[languages.rust]\nparser = "{name}"\n')
        self.render(SAMPLE, error=True)

    def test_missing_base_below_dangling_link(self):
        self.entry.write_text('searchPaths = ["."]\nbaseConfigFiles = ["optional/defaults.toml"]\n')
        (self.config / "optional").symlink_to("absent")
        self.render()

    def test_optional_base(self):
        self.entry.write_text('searchPaths = ["."]\nbaseConfigFiles = ["base.toml"]\n')
        base = self.config / "base.toml"
        self.render()
        base.symlink_to("absent")
        self.render(SAMPLE)
        base.unlink()
        os.mkfifo(base)
        self.render(SAMPLE)
        base.unlink()
        base.write_text("# valid\n")
        base.chmod(0o666)
        self.render(SAMPLE)
        base.chmod(0o600)
        self.render()
        base.write_text("baseConfigFiles = []\n")
        self.render(SAMPLE)
        base.write_text("#" * ((8 << 20) + 1))
        self.render(SAMPLE)

    def test_oversized_inherited_file(self):
        self.host.write_text("; inherits: parent\n")
        parent = self.query("parent")
        parent.write_text(RULE)
        self.render()
        with parent.open("a") as query:
            query.write(";" + "x" * (8 << 20))
        self.render(SAMPLE, error=True)

    def test_inheritance_limit(self):
        path = self.host
        for index in range(31):
            name = f"parent{index}"
            path.write_text(f"; inherits: {name}\n")
            path = self.query(name)
        path.write_text(RULE)
        self.render()
        path.write_text("; inherits: extra\n")
        self.query("extra").write_text(RULE)
        self.render(SAMPLE, error=True)

    def test_inheritance_prose(self):
        for prefix in ("; Example: this inherits the following list: ",
                       "; inherits the following list: ", "; inherits: "):
            with self.subTest(prefix=prefix):
                self.host.write_text(prefix + "x, " * 1025 + "\n" + RULE)
                self.render()
        self.host.write_text(";\u00a0inherits: " + "x," * 1025 + "\n" + RULE)
        self.render()

    def test_inheritance_fanout(self):
        self.query("parent").write_text(RULE)
        self.host.write_text("; inherits: parent,parent\n")
        self.render()
        for prefix in ("; inherits: ", ";;\vinherits\t:\v", ";inherits"):
            with self.subTest(prefix=prefix):
                self.host.write_text(prefix + "parent," * 2000 + "\n")
                self.render(SAMPLE, error=True)


if __name__ == "__main__":
    unittest.main()
