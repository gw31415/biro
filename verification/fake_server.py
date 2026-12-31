"""Adversarial stdio peer used only by verification/cli.py."""
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import unquote, urlsplit

mode = os.environ["FAKE_MODE"]
log = Path(os.environ["FAKE_LOG"])


def record(*fields):
    with log.open("a") as output:
        print(*fields, file=output)


def send(**message):
    body = json.dumps(dict(jsonrpc="2.0", **message), separators=(",", ":")).encode()
    if mode == "ambiguous":
        body = body.replace(b'"version":"1.1.0"', b'"version":"1.1.0","version":"0"')
    raw = b"Content-Length: %d\r\n\r\n" % len(body) + body
    if mode == "header":
        raw = b"Content-Length : 1\r\n" + raw
    if mode == "future" and b'"serverInfo"' in body:
        early = b'{"jsonrpc":"2.0","id":2,"result":{"data":[0,0,3,1,0]}}'
        raw += b"Content-Length: %d\r\n\r\n" % len(early) + early
    if mode == "split":
        for offset in range(0, len(raw), 3):
            sys.stdout.buffer.write(raw[offset:offset+3])
            sys.stdout.buffer.flush()
    else:
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()


def read():
    headers = {}
    while (line := sys.stdin.buffer.readline()) != b"\r\n":
        if not line:
            raise SystemExit(0)
        k, v = line.split(b":", 1)
        headers[k.lower()] = v
    return json.loads(sys.stdin.buffer.read(int(headers[b"content-length"])))


record("pid", os.getpid())
assert sys.argv[1] == "--config-file" and Path(sys.argv[2]).is_absolute()
assert Path(sys.argv[2]).is_file()
record("cwd", Path.cwd())
print("never expose peer stderr", file=sys.stderr, flush=True)
if mode == "broken":
    sys.exit(3)
if mode == "stall":
    time.sleep(15)
if mode == "flood":
    while True:
        send(method="window/logMessage", params={"type": 3, "message": "flood"})

legend = {"tokenTypes": ["number", "keyword", "operator"],
          "tokenModifiers": ["deprecated", "declaration"]}
info = {"name": "kakehashi", "version": "0.0" if mode == "version" else "1.1.0"}
caps = {"positionEncoding": "utf-8" if mode == "encoding" else "utf-16",
        "semanticTokensProvider": {"legend": legend, "full": {"delta": True}}}
requests = 0
while True:
    message = read()
    method = message.get("method", "")
    seq = message.get("id")
    params = message.get("params", {})
    if not method:
        record("reply", seq, message["error"]["code"])
        continue
    record(method)
    if method == "initialize":
        assert params["initializationOptions"]["languages"]["_"]["autoInstall"] is False
        if mode == "oversize":
            sys.stdout.buffer.write(b"Content-Length: 99999999\r\n\r\n")
            sys.stdout.buffer.flush()
            time.sleep(15)
        if mode == "duplicate":
            sys.stdout.buffer.write(b"Content-Length: 3\r\nContent-Length: 4\r\n\r\nnull")
            sys.stdout.buffer.flush()
            continue
        if mode == "config":
            send(method="window/showMessage", params={"type": 1, "message": "invalid"})
        if mode == "rpc":
            send(id="a", method="workspace/configuration", params={})
        send(id=seq, result={"serverInfo": info, "capabilities": caps})
    elif method == "textDocument/didOpen":
        doc = params["textDocument"]
        record("file", unquote(urlsplit(doc["uri"]).path.split("/")[-1]))
        record("lang", doc["languageId"])
        record("size", len(doc["text"].encode()))
    elif method == "textDocument/semanticTokens/full":
        requests += 1
        if mode == "retry" and requests == 1:
            send(id=seq, error={"code": -32801, "message": "ContentModified"})
        elif mode == "null":
            send(id=seq, result=None)
        elif mode == "bad":
            send(id=seq, result={"data": [0, 0, 3, 1, 0, 0, 1, 2, 0, 0]})
        elif mode == "unicode":
            send(id=seq, result={"data": [0, 3, 3, 1, 0, 1, 0, 1, 0, 0]})
        elif mode == "surrogate":
            send(id=seq, result={"data": [0, 1, 1, 1, 0]})
        elif mode == "modifier":
            send(id=seq, result={"data": [0, 0, 1, 2, 1, 1, 0, 1, 2, 2]})
        else:
            send(id=seq, result={"data": [0, 0, 3, 1, 0]})
    elif method == "shutdown":
        assert "params" not in message
        if mode == "shutdown":
            time.sleep(15)
        send(id=seq, result=None)
    elif method == "exit":
        assert "params" not in message
        record("done")
        if mode == "exit":
            time.sleep(15)
        break
