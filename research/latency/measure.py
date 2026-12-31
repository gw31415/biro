"""Compare first use and changed documents. Run with an outer timeout."""
import argparse
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter_ns as clock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "verification"))
from probe import RUNTIME, PATCH, TYPES, MODS

CONFIG = RUNTIME / "kakehashi.toml"
CASES = {"rust": ("rust", "fn main() { let n = 1; }\n"),
         "diff": ("plaintext", PATCH),
         "explicit": ("diff", PATCH),
         "python": ("python", "def f(): return 1\n")}


def fixture(root, case, count):
    caps = dict(general=dict(positionEncodings=["utf-16"]), textDocument=dict(
        semanticTokens=dict(requests={"full": True}, formats=["relative"],
                            tokenTypes=TYPES, tokenModifiers=MODS,
                            overlappingTokenSupport=False, multilineTokenSupport=False)))
    init = dict(processId=None, rootUri=root.as_uri(), capabilities=caps,
                initializationOptions={"languages": {"_": {"autoInstall": False}}})
    lang, source = CASES[case]
    docs = [dict(uri=(root / f"v{i}" / "stdin").as_uri(), languageId=lang, version=1,
                 text=source.replace("1;", f"{i+1};").replace("return 1", f"return {i+1}"))
            for i in range(count)]
    return init, docs


def frames(proc):
    seq = 0

    def send(msg):
        body = json.dumps({"jsonrpc": "2.0", **msg}, separators=(",", ":")).encode()
        proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        proc.stdin.flush()

    def rpc(method, params=None, reply=False):
        nonlocal seq
        msg = {"method": method}
        if params is not None:
            msg["params"] = params
        if reply:
            seq += 1
            msg["id"] = seq
        send(msg)
        while reply:
            size = None
            while (line := proc.stdout.readline()) != b"\r\n":
                if not line:
                    raise EOFError("kakehashi closed stdio")
                key, value = line.split(b":", 1)
                if key.lower() == b"content-length":
                    size = int(value)
            result = json.loads(proc.stdout.read(size))
            if "method" in result:
                if result["method"] == "window/showMessage" and result["params"]["type"] == 1:
                    raise RuntimeError(result)
                if "id" in result:
                    send(dict(id=result["id"], error=dict(code=-32601, message="unsupported")))
                continue
            if result.get("id") != seq or "error" in result:
                raise RuntimeError(result)
            return result["result"]
    return rpc


def stdio(exe, root, init, docs):
    start = clock()
    proc = subprocess.Popen([exe, "--config-file", CONFIG], cwd=root,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    spawned = clock()
    try:
        rpc = frames(proc)
        info = rpc("initialize", init, True)
        assert info["serverInfo"] == {"name": "kakehashi", "version": "1.1.0"}
        rpc("initialized", {})
        ready = clock()
        times, results = [], []
        for doc in docs:
            ref = {"textDocument": {"uri": doc["uri"]}}
            begin = clock()
            rpc("textDocument/didOpen", {"textDocument": doc})
            results.append(rpc("textDocument/semanticTokens/full", ref, True)["data"])
            finished = clock()
            times.append(finished - begin)
            if len(times) == 1:
                first_done = finished
            rpc("textDocument/didClose", ref)
        closing = clock()
        rpc("shutdown", reply=True)
        rpc("exit")
        proc.stdin.close()
        assert proc.wait(timeout=3) == 0
        end = clock()
        return dict(spawn=spawned-start, initialize=ready-spawned,
                    ready=ready-start, first=times[0], to_tokens=first_done-start,
                    batch_to_last=finished-ready,
                    shutdown=end-closing, warm=times[1:]), (
                        info["capabilities"]["semanticTokensProvider"]["legend"], results)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()
        proc.stdin.close()


def direct(exe, root, init, docs, trace=False):
    env = os.environ.copy()
    env.pop("BIRO_QUERY_TRACE", None)
    if trace:
        env["BIRO_QUERY_TRACE"] = "1"
    p = subprocess.run([exe, CONFIG], cwd=root, input=json.dumps([init, docs]).encode(),
                       capture_output=True, env=env, timeout=10)
    if p.returncode:
        raise RuntimeError(p.stderr[-1000:])
    setup, rows, stop, provider = json.loads(p.stdout)
    opened, first, _, _ = rows[0]
    if trace:
        return intervals(p.stderr), (provider["legend"], [r[3]["data"] for r in rows])
    return dict(ready=setup, open_return=opened, after_open=first-opened, first=first,
                batch_to_last=sum(r[2] for r in rows[:-1]) + rows[-1][1],
                to_tokens=setup+first, shutdown=stop, warm=[r[1] for r in rows[1:]]), (
                    provider["legend"], [r[3]["data"] for r in rows])


def intervals(stderr):
    # Measure the union, since compilations can overlap on different threads.
    windows, calls = [], []
    for line in stderr.decode().splitlines():
        parts = line.split()
        if line.startswith("doc "):
            if parts[1] != "-1":
                windows.append([int(parts[2])])
            else:
                windows[-1].append(int(parts[2]))
        if line.startswith("query "):
            _, lang, size, begin, end, ok = parts
            calls.append((int(begin), int(end), lang, size, ok))
    if len(windows) != 2 or not calls:
        raise RuntimeError("missing compiler hook or document boundaries")
    result = {}
    for name, (left, right) in zip(("cold", "next"), windows):
        cursor = left
        covered = 0
        for begin, end, lang, size, ok in sorted(calls):
            if end <= left or begin >= right:
                continue
            label = f"{name}:{lang}:{size}:{ok}"
            result[label] = result.get(label, 0) + min(right, end) - max(left, begin)
            covered += max(0, min(right, end) - max(cursor, begin))
            cursor = max(cursor, end)
        result[name] = right - left
        result[name + "_queries"] = covered
    if not result["cold_queries"]:
        raise RuntimeError("no query compilation on first open")
    return result


def check_spans(case, actual):
    legend, results = actual
    for data in results:
        row = col = 0
        keywords = set()
        for dy, dx, length, kind, _ in zip(*[iter(data)] * 5, strict=True):
            row += dy
            col = dx if dy else col + dx
            if legend["tokenTypes"][kind] == "keyword":
                keywords.add((row, col, length))
        needed = {"rust": {(0, 12, 3)}, "python": {(0, 0, 3)}}.get(case, {(4, 5, 3), (5, 5, 3)})
        if not needed <= keywords:
            raise RuntimeError(f"missing expected keywords: {case}, {keywords}")


def compare(args, root):
    official = args.release or Path(shutil.which("kakehashi")).resolve()
    print(f"Reference: {official}", file=sys.stderr)
    engines = {"release": (stdio, official)}
    if args.build:
        engines.update(local=(stdio, args.build/"kakehashi"), direct=(direct, args.build/"direct"))
    rnd = random.Random(19)
    references = {}
    for run in range(-1, args.n):
        cases = list(args.cases)
        rnd.shuffle(cases)
        for case in cases:
            init, docs = fixture(root, case, args.docs)
            order = list(engines)
            rnd.shuffle(order)
            for name in order:
                driver, exe = engines[name]
                times, actual = driver(exe, root, init, docs)
                check_spans(case, actual)
                if not all(actual[1]):
                    raise RuntimeError(f"{case} needs installed parsers and queries")
                expected = references.setdefault(case, actual)
                if actual != expected:
                    raise RuntimeError(f"token or legend mismatch in {name} {case}")
                if run >= 0:
                    print(json.dumps(dict(case=case, engine=name, run=run, ns=times)), flush=True)
            if args.build and run >= 0:
                times, actual = direct(args.build/"direct", root, init, docs[:2], trace=True)
                if actual != (expected[0], expected[1][:2]):
                    raise RuntimeError("instrumented output changed")
                print(json.dumps(dict(case=case, engine="compile", run=run, ns=times)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=lambda s: Path(s).resolve(strict=True))
    parser.add_argument("--build", type=lambda s: Path(s).resolve())
    parser.add_argument("-n", type=int, default=15)
    parser.add_argument("--docs", type=int, default=11)
    parser.add_argument("--cases", nargs="+", choices=list(CASES), default=list(CASES))
    args = parser.parse_args()
    if not __debug__ or args.docs < 2 or args.n < 1:
        parser.error("use normal Python, >= 2 documents and >= 1 trial")
    with tempfile.TemporaryDirectory() as work:
        compare(args, Path(work).resolve())
