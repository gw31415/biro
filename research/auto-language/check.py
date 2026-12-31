"""Check language resolution with the existing LSP harness and an isolated overlay."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "verification"))
import probe


def patch(name, line):
    return f"--- {name}\n+++ {name}\n@@ -1 +1 @@\n-{line}\n+{line}\n"


def run(root):
    exe = str(Path(shutil.which("kakehashi")).resolve())
    config = root / "kakehashi.toml"
    shutil.copyfile(probe.RUNTIME / config.name, config)
    overlay = root / "queries/diff/injections.scm"
    overlay.parent.mkdir(parents=True)
    query = (HERE / "injections.scm").read_text()
    overlay.write_text(query)

    def tokens(text, name="stdin", lang="plaintext"):
        return probe.request_tokens(exe, root, config, name, lang, text)

    def require(rows, *items):
        for item in items:
            if item not in rows:
                raise AssertionError((item, rows[:30]))

    cases = [
        ("src/lib.rs", "let x = 1;", "keyword", "let"),
        ("pkg/main.py", "def f(): pass", "keyword", "def"),
        ("a.min.js", "const y = 3;", "keyword", "const"),
        ("lib.d.ts", "type T = string;", "keyword", "type"),
        ("app.go", "package main", "keyword", "package"),
        ("hello.cpp", "int x = 2;", "type.defaultLibrary", "int"),
        ("ci.sh", 'echo "$HOME"', "function.defaultLibrary", "echo"),
        ("src/Makefile", "target: dep", "function", "target"),
    ]
    rows = tokens("".join(patch(path, text) for path, text, *_ in cases))
    for i, (path, _, kind, value) in enumerate(cases):
        require(rows, (5*i+3, 1, kind, value), (5*i+4, 1, kind, value))
        print("mixed", path, kind, value)
    require(tokens(probe.RENAME), (3, 1, "keyword", "let"), (4, 1, "keyword", "def"))
    for path in ('"dir.with.dot/my lib.rs"\t2026-12-31', 'src/Foo.RS'):
        require(tokens(patch(path, "let x = 1;")), (4, 1, "keyword", "let"))
    for path in ("n.zzz", "dir.rs/name"):
        require(tokens(patch(path, "let x = 1;")), (4, 0, "operator.declaration", "+let x = 1;"))
    require(tokens(probe.PATCH.replace("\n", "\r\n")), (5, 5, "keyword", "let"))
    require(tokens("let x = 1;\n", "main.rs"), (0, 0, "keyword", "let"))
    require(tokens("#!/usr/bin/env python3\ndef f(): pass\n"), (1, 0, "keyword", "def"))
    require(tokens("let x = 1;\n", lang="rust"), (0, 0, "keyword", "let"))
    for raw in ("\n"+probe.PATCH, "notice\n"+probe.PATCH, "fn main() {}\n"):
        if tokens(raw):
            raise AssertionError("Recheck previously unresolved input " + repr(raw))
    require(tokens("\n"+probe.PATCH, lang="diff"), (6, 5, "keyword", "let"))
    script = """--- script
+++ script
@@ -1,2 +1,2 @@
-#!/usr/bin/env python3
-def f(): pass
+#!/usr/bin/env python3
+def g(): pass
"""
    require(tokens(script), (5, 1, "macro", "#!/usr/bin/env python3"),
            (6, 0, "operator.declaration", "+def g(): pass"))
    files = [root / "old file.rs", root / "new file.rs"]
    for i, f in enumerate(files):
        f.write_text(f"let x = {i};\n")
    result = subprocess.run(["diff", "-u", *files], stdout=subprocess.PIPE)
    if result.returncode != 1:
        raise RuntimeError("expected two different files")
    require(tokens(result.stdout.decode()), (4, 1, "keyword", "let"))
    # Remove all substitutions to test whether raw filenames already work.
    overlay.write_text("\n".join(line for line in query.splitlines() if "#gsub!" not in line))
    for capture in ("@injection.language", "@injection.filename"):
        overlay.write_text(overlay.read_text().replace("@injection.language", capture))
        require(tokens(probe.PATCH), (5, 0, "operator.declaration", "+    let x = 2;"))
    print("OK: mixed languages, path hints, GNU diff, fallbacks, controls")


if __name__ == "__main__":
    if not __debug__ or not os.path.isabs(os.environ.get("KAKEHASHI_DATA_DIR", "")):
        raise SystemExit("Use Python without -O and set an absolute KAKEHASHI_DATA_DIR")
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory).resolve())
