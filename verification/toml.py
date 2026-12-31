"""Exercise a user's TOML-to-Lua injections with optional installed grammars."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

BIN = Path(__file__).resolve().parents[1] / "build/bin/biro"
SGR = re.compile(rb"\x1b\[[0-9;]+m")
RULE = """((pair (bare_key) @_key (string) @injection.content)
  (#lua-match? @_key "^lua_")
  (#lua-match? @injection.content "{pattern}")
  (#set! injection.language "lua")
  (#offset! @injection.content 0 {start} 0 -{end}))
"""
RULES = ";; extends\n" + "".join(
    RULE.format(pattern=pattern, start=start, end=end)
    for pattern, start, end in [(r"^'[^']", 1, 1), (r"^'''\n", 4, 3),
                                (r"^'''\r\n", 5, 3), (r'^\"\"\"\n', 4, 3)]
)


def cases():
    for value, eol in [(b"'local x = 1; return x'", b"\n"),
                       (b'"""\nlocal x = 1\nreturn x\n"""', b"\n"),
                       (b"'''\nlocal x = 1\nreturn x\n'''", b"\n"),
                       (b"'''\r\nlocal x = 1\r\nreturn x\r\n'''", b"\r\n")]:
        source = b"plain = " + value + eol + b"lua_body = " + value + eol
        yield "toml", source
        lines = source.splitlines(keepends=True)
        header = b"--- a.toml\n+++ b.toml\n@@ -0,0 +1,%d @@\n" % len(lines)
        yield "diff", header + b"".join(b"+" + line for line in lines)


def check(home, data):
    config = home / ".config/kakehashi"
    query = config / "queries/toml/injections.scm"
    query.parent.mkdir(parents=True)
    (home / "assets").symlink_to(data)
    (config / "kakehashi.toml").write_text('searchPaths = [".", "~/assets"]\n')
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(config.parent),
               XDG_CACHE_HOME=str(home / ".cache"), KAKEHASHI_DATA_DIR=str(home / "absent"))

    def render(lang, source):
        p = subprocess.run([BIN, "--color=always", "-l", lang], cwd=home, env=env,
                           input=source, capture_output=True, check=True, timeout=6)
        assert not p.stderr and SGR.sub(b"", p.stdout) == source, p
        return p.stdout.split(b"lua_body", 1)

    controls = [render(*case) for case in cases()]
    query.write_text(RULES)
    for case, (plain, before) in zip(cases(), controls):
        ordinary, after = render(*case)
        opening = b"\x1b[33m" + case[1].split(b"plain = ", 1)[1][:1]
        assert ordinary == plain and opening in ordinary, ordinary
        assert opening in before, before
        for word in (b"local", b"return"):
            keyword = b"\x1b[35m" + word + b"\x1b[0m"
            assert keyword not in plain + before and keyword in after, (plain, before, after)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        BIN = Path(sys.argv[1]).resolve()
    base = Path.home() / "Library/Application Support" if sys.platform == "darwin" else Path(
        os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    data = Path(os.environ.get("KAKEHASHI_DATA_DIR", base / "kakehashi")).resolve()
    for lang in ("toml", "lua"):
        if not any((data / "parser" / (lang + ext)).is_file() for ext in (".so", ".dylib")):
            print(f"Skipping TOML-to-Lua checks. Missing {lang} grammar in {data}")
            sys.exit(0)
    with tempfile.TemporaryDirectory() as root:
        check(Path(root).resolve(), data)
    print("TOML-to-Lua injection checks passed")
