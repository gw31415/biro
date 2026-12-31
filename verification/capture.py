"""Exercise direct capture painting with installed grammars and user overlays."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from controls import SGR, plain_diff

BIN = Path(__file__).resolve().parents[1] / "build/bin/biro"


def sgr(params, text):
    return b"\x1b[" + params + b"m" + text + b"\x1b[0m"


def check(home, data):
    config = home / ".config/kakehashi"
    config.mkdir(parents=True)
    theme = config.parent / "tree-sitter/config.json"
    theme.parent.mkdir()
    (home / "assets").symlink_to(data)
    (config / "kakehashi.toml").write_text('searchPaths = [".", "~/assets"]\n')
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(config.parent),
               XDG_CACHE_HOME=str(home / ".cache"), KAKEHASHI_DATA_DIR=str(home / "absent"))

    def installed(*names):
        for name in names:
            if not any((data / "parser" / (name + ext)).is_file() for ext in (".so", ".dylib")):
                print(f"Skipping {'/'.join(names)} check. Missing {name} parser in {data}")
                return False
        return True

    def render(lang, text, failed=False):
        p = subprocess.run([BIN, "--color=always", "-l", lang], cwd=home, env=env,
                           input=text, capture_output=True, check=True, timeout=6)
        if failed:
            assert p.stdout == text and p.stderr == b"biro: highlighting unavailable\n", p.stderr
        else:
            assert not p.stderr, p.stderr
            assert (plain_diff(p.stdout) if lang == "diff" else SGR.sub(b"", p.stdout)) == text
        return p.stdout

    def overlay(lang, query, name="highlights"):
        path = config / "queries" / lang / (name + ".scm")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(query)
        return path

    rust = b"fn demo() { let yes = true; let ch = 'x'; foo.call(); } // tail\n"
    out = render("rust", rust)
    for params, part in [(b"34", b"demo"), (b"35", b"true"), (b"33", b"'x'"),
                         (b"34", b"call"), (b"2", b"// tail")]:
        assert sgr(params, part) in out, out
    theme.write_text(json.dumps({"theme": {"variable": "red", "method": "green",
                                           "function.method": 123}}))
    out = render("rust", rust)
    assert sgr(b"34", b"demo") in out, out
    out = render("python", b"foo.call()\n")
    assert sgr(b"38;5;123", b"call") in out, out
    theme.unlink()
    out = render("python", b"@custom\nclass C:\n    def __init__(self): pass\n")
    assert sgr(b"36", b"@custom") in out and sgr(b"34", b"__init__") in out, out

    if installed("markdown", "markdown_inline"):
        md = (b"# Intro *inside*\r\n\r\n~~strike~~ **bold** and *em* [label](https://example.org)\r\n"
              b"\r\n```rust\nlet x = 42;\n```\n")
        out = render("markdown", md)
        for params, part in [(b"1;34", b"# Intro "), (b"1;3;34", b"*inside*"),
                             (b"9", b"~~strike~~"), (b"1", b"**bold**"), (b"3", b"*em*"),
                             (b"4;36", b"[label](https://example.org)"), (b"35", b"let")]:
            assert sgr(params, part) in out, out
        block = md + b"\n"
        assert render("markdown", block * 100) == render("markdown", block) * 100
        theme.write_text(json.dumps({"theme": {"markup.heading": "green", "markup.strong": {},
                                               "markup.link": "red", "markup.link.url": 123,
                                               "spell": "red", "conceal": "red"}}))
        out = render("markdown", md)
        assert sgr(b"32", b"# Intro ") in out and b" **bold** and " in out, out
        assert sgr(b"31", b"[label](") in out and sgr(b"38;5;123", b"https://example.org") in out, out
        theme.unlink()

    if installed("markdown", "html", "javascript"):
        md = b"> ```html\n> <script>const x=42;\n> alert(x)</script>\n> ```\n"
        out = render("markdown", md)
        assert sgr(b"2;35", b"const") in out and sgr(b"2;36", b"42") in out, out
        # A whole-program capture must still skip the excluded quote prefix.
        js = overlay("javascript", "((program) @keyword (#set! priority 500))\n")
        out = render("markdown", md)
        line = b"\n" + sgr(b"2;33", b"> ") + sgr(b"2;35", b"alert(x)")
        assert sgr(b"2;35", b"const x=42;") + line in out, out

        # Keep quote prefixes outside the guest capture across batches, including
        # siblings with many holes or a single oversized span and a final empty fence.
        blocks = []
        for i in range(550):
            value = str(i).encode() if i != 300 else b"1" * 33000
            block = out.replace(b"42", value)
            if i % 16 == 0:
                block = block.replace(line, line * 10)
            blocks.append(block + b"\n")
        opening, _, _, closing = out.splitlines(keepends=True)
        blocks.append(opening + closing)
        expected = b"".join(blocks)
        assert render("markdown", SGR.sub(b"", expected)) == expected
        js.unlink()

        script = b"<script>const x=1234;</script>\n\n"
        painted = render("markdown", script)
        assert sgr(b"35", b"const") in painted and sgr(b"36", b"1234") in painted, painted
        values = [str(i).encode() for i in range(550)]
        assert render("markdown", b"".join(script.replace(b"1234", v) for v in values)) == b"".join(
            painted.replace(b"1234", v) for v in values)

    if installed("diff"):
        header = b"--- a.rs\n+++ b.rs\n@@ -0,0 +1 @@\n"
        patch = header + b"+let x = 2;\n"
        theme.write_text('{"theme":{"diff":"blue"}}')
        out = render("diff", patch)
        assert out.startswith(header + sgr(b"34", b"+") + sgr(b"35", b"let")), out
        # A successful injected clear must survive through side projection.
        overlay("diff", '''((addition) @injection.content
            (#offset! @injection.content 0 1 0 0)
            (#set! injection.include-children)
            (#set! injection.language "python"))
        ''', "injections")
        overlay("python", "((module) @none (#set! priority 500))\n")
        assert render("diff", patch) == header + sgr(b"34", b"+") + patch[len(header)+1:]
        theme.unlink()

    source = b'let abcdef = "  hi  ";\r\n'
    overlay("rust", '''
        ((identifier) @keyword (#offset! @keyword 0 0 0 -2))
        ((identifier) @markup.strong (#offset! @markup.strong 0 2 0 0))
        ((string_content) @string (#trim! @string 0 1 0 1) (#gsub! @string "hi" "bye"))
        ((let_declaration (identifier) @_guard) @number (#lua-match? @_guard "^no$"))
    ''')
    assert render("rust", source) == (b"let " + sgr(b"35", b"ab") + sgr(b"1;35", b"cd") +
                                      sgr(b"1", b"ef") + b' = "  ' + sgr(b"33", b"hi") + b'  ";\r\n')

    overlay("rust", '''
        ((identifier) @string (#set! priority 103) (#set! priority 101) (#set! @string priority 200))
        ((identifier) @keyword (#set! @keyword priority 50) (#set! @keyword priority 102))
        ((integer_literal) @function (#set! priority 101) (#set! priority 200) (#set! @function priority 10))
        ((integer_literal) @number (#set! priority 105))
    ''')
    assert render("rust", b"let x = 2;") == b"let " + sgr(b"35", b"x") + b" = " + sgr(b"34", b"2") + b";"

    overlay("rust", '((MISSING ";") @keyword (#offset! @keyword 0 -1 0 0))\n')
    assert render("rust", b"fn f(){ let x=1 }") == b"fn f(){ let x=" + sgr(b"35", b"1") + b" }"

    deep = b"(" * 11500 + b"x" + b")" * 11500
    for predicate in ("has-ancestor?", "not-has-ancestor?"):
        overlay("rust", f'((identifier) @string @_guard (#{predicate} @_guard "block"))\n')
        out = render("rust", b"fn f(){x;}\n")
        assert (sgr(b"33", b"x") in out) == (predicate == "has-ancestor?"), out
        assert (sgr(b"33", b"f") in out) == (predicate == "not-has-ancestor?"), out
        render("rust", b"fn f(){" + deep + b";}\n", failed=True)
    if installed("cpp"):
        render("cpp", b"int f(){return " + deep.replace(b"x", b"foo()") + b";}\n", failed=True)

    overlay("rust", "(identifier) @string\n")
    overlay("python", "(identifier) @number\n")
    nested = b"fn f(){" + deep + b";}\n"
    assert sgr(b"33", b"x") in render("rust", nested)
    for predicate in ("has-ancestor?", "not-has-ancestor?"):
        injections = overlay("rust", f'''((identifier) @injection.content
            (#{predicate} @injection.content "block")
            (#set! injection.language "python"))
        ''', "injections")
        shallow = b"fn f(){x;}"
        out = render("rust", shallow)
        assert (sgr(b"36", b"x") in out) == (predicate == "has-ancestor?"), out
        assert (sgr(b"36", b"f") in out) == (predicate == "not-has-ancestor?"), out
        render("rust", nested, failed=True)
        injections.unlink()

    # One quantified helper can trigger a separate ancestor walk per argument.
    injections = overlay("rust", '''((arguments ((identifier) @_guard ",")+ ) @injection.content
        (#has-ancestor? @_guard "never")
        (#set! injection.language "python"))
    ''', "injections")
    assert sgr(b"33", b"x") in render("rust", nested)
    many = b"fn f(){" + b"(" * 2500 + b"foo(" + b"x," * 120 + b")" * 2501 + b";}\n"
    render("rust", many, failed=True)
    injections.unlink()

    overlay("rust", "((source_file (let_declaration)+ @keyword) (#trim! @keyword))\n")
    render("rust", b"let x=0;\n" * 3100, failed=True)

    # The combined Python token spans two Rust identifiers. Its gap contains
    # independent injections at identical positions but with different syntax per file.
    overlay("rust", "(identifier) @string")
    overlay("python", "(identifier) @number (integer) @function (true) @keyword")
    overlay("rust", '''
        ((identifier) @injection.content (#set! injection.combined) (#set! injection.language "python"))
        ((string_content) @injection.content (#set! injection.include-children)
            (#set! injection.language "python"))
        ((block_comment) @injection.content (#offset! @injection.content 0 2 0 -2)
            (#set! injection.include-children) (#set! injection.language "python"))
    ''', "injections")
    files = [home / "a.rs", home / "b.rs"]
    expected = []
    for phase, path in enumerate(files):
        rows = [sgr(b"35", b"Tr") + b";\n"]
        for i in range(550):
            number = f"{i:010}".encode()
            token = sgr(b"34", b"1" + number) if (i + phase) % 2 else sgr(b"36", b"x" + number)
            rows.append(b'"' + token + b'";\n')
            if i % 100 == 0:
                rows.append(b"/*" + sgr(b"36", b"gap") + b"*/\n")
        rows.append(sgr(b"35", b"ue") + b";\n")
        expected.append(b"".join(rows))
        path.write_bytes(SGR.sub(b"", expected[-1]))
    p = subprocess.run([BIN, "--color=always", "-l", "rust", *files], cwd=home, env=env,
                       capture_output=True, check=True, timeout=6)
    assert not p.stderr, p.stderr
    assert p.stdout == b"".join(expected)

    # An unterminated triple quote must not affect the next Python scanner.
    overlay("python", "(function_definition name: (identifier) @function) (return_statement) @keyword")
    broken = b'"\ndef broken():\n    return \'\'\'unfinished\n";\n'
    valid = b'"\ndef ready():\n    if True:\n        return 123\n";\n'
    bad_out = render("rust", broken)
    good_out = render("rust", valid)
    assert sgr(b"34", b"ready") in good_out and sgr(b"35", b"return 123") in good_out, good_out
    batch = (broken + valid) * 100 + broken
    marker = valid.replace(b"ready", b"final_marker")
    assert render("rust", batch + marker) == (
        (bad_out + good_out) * 100 + bad_out + good_out.replace(b"ready", b"final_marker"))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        BIN = Path(sys.argv[1]).resolve()
    base = Path.home() / "Library/Application Support" if sys.platform == "darwin" else Path(
        os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    with tempfile.TemporaryDirectory() as root:
        check(Path(root).resolve(), Path(os.environ.get("KAKEHASHI_DATA_DIR", base / "kakehashi")).resolve())
    print("Capture checks passed")
