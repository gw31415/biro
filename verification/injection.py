"""Compare real CLI output with only the user's injection layer changed."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from controls import SGR, plain_diff

BIN = Path(__file__).resolve().parents[1] / "build/bin/biro"
KEYWORD = rb"\x1b\[[0-9;]*35[0-9;]*mdef\x1b\[0m"
RUST = b'let s = "def example(): return 45";\n'
PROJECTED = b"--- a.rs\n+++ b.rs\n@@ -0,0 +1 @@\n+" + RUST
DIFF = b"--- a.zzbiro\n+++ b.zzbiro\n@@ -0,0 +1 @@\n+def example(): return 45\n"
NESTED = b"--- a.diff\n+++ b.diff\n@@ -0,0 +1 @@\n+diff --git a/x b/x\n"
RULE = '''((string_literal) @injection.content
  (#offset! @injection.content 0 1 0 -1)
  (#set! injection.include-children)
  (#set! injection.language "python"))
'''
PARENT = '''((addition) @injection.content
  (#offset! @injection.content 0 1 0 0)
  (#set! injection.include-children)
  (#set! injection.language "python"))
'''


def check_inheritance(home, data):
    config = home / ".config/kakehashi"
    sub = config / "profiles"
    sub.mkdir(parents=True)
    (home / "assets").symlink_to(data)
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(config.parent),
               KAKEHASHI_DATA_DIR=str(home / "absent"), XDG_CACHE_HOME=str(home / ".cache"))

    def render(lang="rust", exhausted=False):
        p = subprocess.run([BIN, "--color=always", "-l", lang], cwd=home, env=env,
                           input=RUST, capture_output=True, timeout=6, check=True)
        if exhausted:
            assert p.stdout == RUST and p.stderr == b"biro: highlighting unavailable\n", p
        else:
            assert not p.stderr and SGR.sub(b"", p.stdout) == RUST, p
            assert b"\x1b[35mlet" in p.stdout, p
        return p.stdout

    (config / "kakehashi.toml").write_text(
        'searchPaths = ["~/assets"]\nbaseConfigFiles = ["profiles/base.toml"]\n')
    base = sub / "base.toml"
    query = sub / "embedded.scm"
    (sub / "host.scm").write_text('"let" @keyword\n')
    host = '{ path = "host.scm", kind = "highlights" }'
    entry = '{ path = "embedded.scm", kind = "injections" }'
    base.write_text(f'[languages.rust]\nqueries = [{host}, {entry}]\n')
    query.write_text(RULE)
    assert re.search(KEYWORD, render())
    query.write_text("; no injection\n")
    assert not re.search(KEYWORD, render())

    # Count repeated reads, even when the same file is referenced each time.
    query.write_text(";" + "x" * (256 * 1024 - 2) + "\n")
    for count in (2, 33):
        base.write_text('[languages.rust]\nqueries = [' + ', '.join([host] + [entry] * count) + ']\n')
        render(exhausted=count == 33)

    # Only the requested language spends the document load budget.
    for count in (2, 32, 33):
        parent = "rust"
        with base.open("w") as f:
            for i in range(count):
                f.write(f'[languages.derived{i}]\nbase = "{parent}"\n')
                parent = f"derived{i}"
        render()
        render(parent, exhausted=count >= 32)  # The parser itself costs one load.

    # Excessive config expansion discards the settings but leaves defaults usable.
    env["KAKEHASHI_DATA_DIR"] = str(data)
    with base.open("a") as f:
        f.write('[languages.rust]\nparser = "absent.so"\n')
        for i in range(33, 129):
            f.write(f'[languages.derived{i}]\nbase = "derived{i - 1}"\n')
    render()


def check(home, data):
    config = home / ".config/kakehashi"
    config.mkdir(parents=True)
    settings = config / "kakehashi.toml"
    (home / "assets").symlink_to(data)
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(config.parent),
               KAKEHASHI_DATA_DIR=str(home / "absent"), XDG_CACHE_HOME=str(home / ".cache"))

    def render(source, injected, diagnostic=b"", args=None):
        lang = "rust" if source == RUST else "diff"
        if args is None:
            args = ["-l", lang]
        result = subprocess.run([BIN, "--color=always", *args], cwd=home,
                                input=source, env=env, capture_output=True, timeout=6, check=True)
        out = result.stdout
        assert result.stderr == diagnostic and (SGR.sub(b"", out) if source == RUST else plain_diff(out)) == source, result
        assert bool(re.search(KEYWORD, out)) == injected, out
        return out

    # A workspace file in cwd must never be consulted.
    (home / "kakehashi.toml").write_text('searchPaths = ["~/assets"]')
    assert render(RUST, False) == RUST
    settings.write_text("invalid [")
    assert render(RUST, False) == RUST
    settings.unlink()
    os.mkfifo(settings)
    assert render(RUST, False) == RUST
    settings.unlink()

    settings.write_text('searchPaths = [".", "~/assets"]\n')
    control = render(RUST, False)
    assert b"\x1b[35mlet" in control, control
    render(PROJECTED, False)
    render(DIFF, False)

    def overlay(lang, name, rule):
        path = config / "queries" / lang / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rule)

    overlay("rust", "injections.scm", ";; extends\n" + RULE)
    render(RUST, True)
    render(PROJECTED, True)
    has_diff = any((data / "parser" / ("diff" + ext)).is_file() for ext in (".so", ".dylib"))
    if has_diff:
        overlay("diff", "highlights.scm", '(command "diff" @keyword)\n')
        nested = render(NESTED, False)
        assert b"\x1b[35mdiff\x1b[0m" in nested, nested
    else:
        print(f"Skipping nested diff and parent injection checks. Missing diff grammar in {data}")
    overlay("diff", "injections.scm", ";; extends\n" + PARENT)
    render(DIFF, has_diff)

    # Diff aliases keep their own injections while the patch renderer
    # validates hunk counts, styles signs and underlines changed bytes.
    settings.write_text('searchPaths = ["~/assets"]\n[languages.mydiff]\nbase = "diff"\n'
                        'queries = [{ path = "parent.scm", kind = "injections" }]\n')
    (config / "parent.scm").write_text(PARENT)
    patch = (b"--- a.zzbiro\n+++ b.zzbiro\n@@ -1 +1 @@\n"
             b"-def example(): return 44\n+def example(): return 45\n")
    name = "replacement.mydiff"
    (home / name).write_bytes(patch)
    render(patch, False)
    explicit = render(patch, has_diff, args=["-l", "mydiff"])
    assert render(patch, has_diff, args=[name]) == explicit
    for mark in (b"\x1b[31m-\x1b[0m", b"\x1b[32m+\x1b[0m", b"\x1b[4m4\x1b[0m"):
        assert mark in explicit, explicit
    assert re.search(rb"\x1b\[4(?:;36)?m5\x1b\[0m", explicit), explicit
    malformed = patch.replace(b"+1 @@", b"+1,2 @@")
    assert render(malformed, False, args=["-l", "mydiff"]) == malformed

    # An inheritance-only root supplies settings, not a diff grammar.
    settings.write_text('searchPaths = ["~/assets"]\n[languages.diff]\nbase = "diff"\n'
                        '[languages.rust]\nbase = "diff"\n')
    (home / "sample.rs").write_bytes(RUST)
    assert render(RUST, False, args=["sample.rs"]) == control

    # A derived grammar has its own injection query over the base parser.
    settings.write_text('searchPaths = ["~/assets"]\n[languages.biroguest]\nbase = "rust"\n'
                        'queries = [{ path = "embedded.scm", kind = "injections" }]\n')
    query = config / "embedded.scm"
    query.write_text(RULE)
    name = "file.biroguest"
    (home / name).write_bytes(RUST)
    direct = render(RUST, True, args=["-l", "biroguest", name])
    assert render(RUST, True, args=[name]) == direct
    render(PROJECTED.replace(b".rs", b".biroguest"), True)
    with settings.open("a") as f:
        f.write('[languages.bash]\nbase = "biroguest"\n')
    render(b"#!/bin/bash\n" + RUST, True, args=[])
    render(RUST, False)

    settings.write_text('searchPaths = ["~/assets"]\n[languages.rust]\n'
                        'queries = [{ path = "embedded.scm", kind = "injections" }]\n')
    query = config / "embedded.scm"
    query.write_text(RULE)
    render(RUST, True)
    query.write_text(RULE.replace("python", "missing-biro-grammar"))
    render(RUST, False)
    with settings.open("a") as f:
        f.write('[languages.biroguest]\nbase = "python"\n')
        for i in range(40):
            f.write(f"[languages.unrelated{i}]\n")
    query.write_text(RULE.replace("python", "biroguest"))
    render(RUST, True)
    # An injected alias must retain its own query over the base grammar.
    with settings.open("a") as f:
        f.write('[languages.embedded]\nbase = "python"\n'
                'queries = [{ path = "guest.scm", kind = "highlights" }]\n')
    (config / "guest.scm").write_text('"def" @number\n')
    query.write_text(RULE.replace("python", "embedded"))
    assert b"\x1b[36mdef\x1b[0m" in render(RUST, False)

    # Direct resolution wins even if the normalized token (py → python)
    # would try to open an invalid parser.
    with settings.open("a") as f:
        f.write('[languages.py]\nbase = "rust"\n'
                'queries = [{ path = "guest.scm", kind = "highlights" }]\n'
                '[languages.python]\nparser = "unused.so"\n')
    (config / "guest.scm").write_text('(identifier) @keyword\n')
    (config / "unused.so").write_bytes(b"invalid")
    query.write_text(RULE.replace("python", "py"))
    assert b"\x1b[35mexample\x1b[0m" in render(RUST, True)

    query.unlink()
    os.mkfifo(query)
    unavailable = b"biro: highlighting unavailable\n"
    render(RUST, False, unavailable)

    # A missing optional library is normal. A broken one must discard the
    # whole result, including earlier successfully highlighted file sides.
    settings.write_text('searchPaths = ["~/assets"]\n[languages.rust]\nparser = "broken.so"\n')
    mixed = b"--- a.py\n+++ b.py\n@@ -0,0 +1 @@\n+def example(): pass\n" + PROJECTED
    assert render(RUST, False) == RUST
    render(mixed, True)
    (config / "broken.so").write_bytes(b"invalid library")
    assert render(RUST, False, unavailable) == RUST
    assert render(mixed, False, unavailable) == mixed


if __name__ == "__main__":
    if len(sys.argv) > 1:
        BIN = Path(sys.argv[1]).resolve()
    base = Path.home() / "Library/Application Support" if sys.platform == "darwin" else Path(
        os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    with tempfile.TemporaryDirectory() as root:
        check(Path(root), Path(os.environ.get("KAKEHASHI_DATA_DIR", base / "kakehashi")))
    with tempfile.TemporaryDirectory() as root:
        check_inheritance(Path(root), Path(os.environ.get("KAKEHASHI_DATA_DIR", base / "kakehashi")))
    print("User-configured injection checks passed")
