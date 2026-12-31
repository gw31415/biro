"""Standalone kakehashi LSP experiment. No biro executable or Python packages required."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading

RUNTIME = Path(__file__).resolve().parents[1] / "research/auto-language/fixture"
TYPES = ("namespace type class enum interface struct typeParameter parameter variable "
         "property enumMember event function method macro keyword modifier comment "
         "string number regexp operator decorator").split()
MODS = ("declaration definition readonly static deprecated abstract async "
        "modification documentation defaultLibrary").split()
LANGUAGES = [
    ("src/lib.rs", "let x = 1;", "keyword", "let"),
    ("pkg/main.py", "def f(): pass", "keyword", "def"),
    ("a.min.js", "const y = 3;", "keyword", "const"),
    ("lib.d.ts", "type T = string;", "keyword", "type"),
    ("app.go", "package main", "keyword", "package"),
    ("hello.cpp", "int x = 2;", "type.defaultLibrary", "int"),
    ("ci.sh", 'echo "$HOME"', "function.defaultLibrary", "echo"),
    ("src/Makefile", "target: dep", "function", "target"),
]
PATCH = """--- a.rs
+++ b.rs
@@ -1,3 +1,3 @@
 fn f() {
-    let x = 1;
+    let x = 2;
 }
"""
MIXED = PATCH + """--- c.py
+++ d.py
@@ -1 +1 @@
-def f(): pass
+def g(): pass
"""
RENAME = "--- a.rs\t2026-01-01\n+++ b.py\t2026-01-02\n@@ -1 +1 @@\n-let x = 3;\n+def one(): pass\n"
COMMENT = """--- a.rs
+++ b.rs
@@ -1,3 +1 @@
-/* open
-let old = 1;
-*/
+let new = 2;
"""
GAP = """--- a.rs
+++ b.rs
@@ -1 +1 @@
-/* open
+let new = 2;
@@ -15,2 +15 @@
-let old = 1;
-*/
+let end = 3;
"""


def request_tokens(exe, root, config, name, lang, text):
    proc = subprocess.Popen([exe, "--config-file", config], cwd=root,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    def send(**msg):
        data = json.dumps(dict(jsonrpc="2.0", **msg), ensure_ascii=False).encode()
        proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(data) + data)
        proc.stdin.flush()

    def rpc(method, params, seq=None):
        msg = {"method": method}
        if params is not None:
            msg["params"] = params
        if seq is not None:
            msg["id"] = seq
        send(**msg)
        while seq:
            headers = {}
            while (line := proc.stdout.readline()) != b"\r\n":
                if not line:
                    raise EOFError("kakehashi disconnected")
                key, val = line.split(b":", 1)
                headers[key.lower()] = val
            msg = json.loads(proc.stdout.read(int(headers[b"content-length"])))
            if "method" in msg:
                if msg["method"] == "window/showMessage" and msg["params"]["type"] == 1:
                    raise RuntimeError(msg["params"]["message"])
                if "id" in msg:
                    send(id=msg["id"], error={"code": -32601, "message": "unsupported"})
                continue
            if msg["id"] != seq or "error" in msg:
                raise RuntimeError(msg)
            return msg["result"]

    deadline = threading.Timer(10, proc.kill)
    deadline.start()
    try:
        caps = {"general": {"positionEncodings": ["utf-16"]}, "textDocument": {
            "semanticTokens": dict(requests={"full": True}, tokenTypes=TYPES,
                                   tokenModifiers=MODS, formats=["relative"],
                                   overlappingTokenSupport=False, multilineTokenSupport=False)}}
        init = rpc("initialize", dict(processId=None, rootUri=root.as_uri(), capabilities=caps,
                   initializationOptions={"languages": {"_": {"autoInstall": False}}}), 1)
        assert init["serverInfo"] == {"name": "kakehashi", "version": "1.1.0"}, init["serverInfo"]
        assert init["capabilities"].get("positionEncoding", "utf-16") == "utf-16"
        legend = init["capabilities"]["semanticTokensProvider"]["legend"]
        rpc("initialized", {})
        doc = dict(uri=(root / "virtual" / name).as_uri())
        rpc("textDocument/didOpen", dict(textDocument=dict(**doc, languageId=lang,
                                                          version=1, text=text)))
        data = rpc("textDocument/semanticTokens/full", dict(textDocument=doc), 2)["data"]
        rpc("textDocument/didClose", dict(textDocument=doc))
        rpc("shutdown", None, 3)
        rpc("exit", None)
        proc.stdin.close()
        assert proc.wait(timeout=2) == 0
    finally:
        deadline.cancel()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdin.close()
        proc.stdout.close()

    lines = text.split("\n")
    result = []
    row = col = 0
    assert len(data) % 5 == 0
    for dy, dx, length, kind, bits in zip(*[iter(data)] * 5):
        row += dy
        col = (0 if dy else col) + dx
        raw = lines[row].encode("utf-16-le")
        assert length > 0 and 2 * (col + length) <= len(raw)
        token = raw[2 * col:2 * (col + length)].decode("utf-16-le")
        names = [legend["tokenTypes"][kind]]
        names.extend(m for i, m in enumerate(legend["tokenModifiers"]) if bits & (1 << i))
        result.append((row, col, ".".join(names), token))
    return result


def run(root):
    exe = str(Path(shutil.which("kakehashi")).resolve())
    profile = RUNTIME / "kakehashi.toml"
    def check(label, config, text, required, forbidden=(), name="stdin", lang="diff"):
        rows = request_tokens(exe, root, config, name, lang, text)
        for item in required:
            assert item in rows, (label, item, rows)
        for item in forbidden:
            assert item not in rows, (label, item, rows)
        print(label, json.dumps(rows, ensure_ascii=False))

    stock = root / "stock.toml"
    stock.write_text("[languages._]\nautoInstall = false\n")
    mapping = root / "mapping.toml"
    mapping.write_text(profile.read_text())
    minus = (4, 0, "operator.deprecated", "-    let x = 1;")
    plus = (5, 0, "operator.declaration", "+    let x = 2;")
    keyword = (5, 5, "keyword", "let")
    check("stock", stock, PATCH, [(2, 0, "decorator", "@@ -1,3 +1,3 @@")],
          [minus, plus, keyword])
    check("mapping", mapping, PATCH, [minus, plus], [keyword])
    check("mixed", profile, MIXED, [
        (3, 1, "keyword", "fn"), (4, 5, "keyword", "let"), keyword,
        (4, 0, "operator.deprecated", "-    "), (5, 0, "operator.declaration", "+    "),
        (4, 13, "number", "1"), (5, 13, "number", "2"),
        (10, 1, "keyword", "def"), (11, 5, "function", "g")])
    check("rename", profile, RENAME, [(3, 1, "keyword", "let"), (4, 1, "keyword", "def")])
    check("unknown", profile, PATCH.replace(".rs", ".zzz"), [minus, plus], [keyword])
    check("auto", profile, PATCH, [keyword], name="a.diff", lang="plaintext")
    check("unicode", profile, 'fn f() { let s = "🍣"; let n = 1; }\n',
          [(0, 17, "string", '"🍣"'), (0, 23, "keyword", "let")],
          name="a.rs", lang="plaintext")
    check("explicit", profile, "let n = 1;\n", [(0, 0, "keyword", "let")], lang="rust")
    split = (4, 1, "keyword", "let")
    check("line-comment", profile, COMMENT, [split])
    check("line-gap", profile, GAP, [(6, 1, "keyword", "let")])
    # Only now add the overlay next to the temporary mapping-only profile.
    rel = Path("queries/diff/injections.scm")
    (root / rel).parent.mkdir(parents=True)
    overlay = (root / rel)
    test_query = (RUNTIME / rel).read_text()
    raw_names = "\n".join(line for line in test_query.splitlines() if "#gsub!" not in line)
    overlay.write_text(raw_names.replace("@injection.language", "@injection.filename"))
    check("filename", mapping, PATCH, [minus, plus], [keyword])
    overlay.write_text("""([(addition) (deletion) (context)] @injection.content
        (#set! injection.language "rust")
        (#set! injection.include-children)
        (#set! injection.combined)
        (#offset! @injection.content 0 1 0 0))
""")
    check("combined-shared", mapping, GAP, [(4, 1, "comment", "let new = 2;")])
    overlay.write_text(test_query.replace(
        "(#set! injection.include-children)", "(#set! injection.include-children)\n (#set! injection.combined)"))
    check("combined-comment", mapping, COMMENT, [(4, 1, "comment", "let old = 1;")])
    check("combined-gap", mapping, GAP, [(6, 1, "comment", "let old = 1;"), split])


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without Python -O")
    if not os.path.isabs(os.environ.get("KAKEHASHI_DATA_DIR", "")):
        raise SystemExit("Set KAKEHASHI_DATA_DIR to the absolute path of the test assets")
    with tempfile.TemporaryDirectory() as d:
        run(Path(d).resolve())
