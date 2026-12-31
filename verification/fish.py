"""Optional end-to-end tests of the example fish functions with a real biro."""
import os
from pathlib import Path
import pty
import select
import subprocess
import tempfile
import tty

ROOT = Path(__file__).resolve().parents[1]
env = dict(os.environ, PATH=f"{ROOT}/build/bin:{os.environ['PATH']}", TERM="xterm", NO_COLOR="")
prefix = "source examples/idiff.fish; source examples/bview.fish; "


def run(cmd, *paths, stdout=subprocess.PIPE, data=b"", code=0):
    p = subprocess.run(["fish", "--no-config", "-c", prefix + cmd, *paths], env=env,
                       cwd=ROOT, input=data, stdout=stdout, stderr=subprocess.PIPE, timeout=6)
    assert (p.returncode, p.stderr) == (code, b""), (p.returncode, p.stderr)
    return p.stdout


def read_output(master):
    data = bytearray()
    while select.select([master], [], [], .05 if data else 1)[0]:
        data.extend(os.read(master, 4096))
    assert data
    return bytes(data)


with tempfile.TemporaryDirectory() as folder:
    env["XDG_CONFIG_HOME"] = str(Path(folder).resolve())
    old, new = (Path(folder) / name for name in ("old file.rs", "new file.rs"))
    old.write_text("let x = 1;\n")
    new.write_text("let x = 2;\n")
    assert run("idiff $argv", old, old) == b""
    diff = run("idiff $argv", old, new, code=1)
    assert diff == subprocess.run(["diff", "-u", old, new], capture_output=True, timeout=6).stdout
    env["PAGER"] = "exit 7"
    assert run("bview $argv", new) == new.read_bytes()
    raw = b"\x1b[2J\xff\0\r"
    assert run("bview", data=raw) == raw
    master, slave = pty.openpty()
    try:
        tty.setraw(slave)
        for pager, no_color, color in [
            ("cat; exit 7", "", True), ("cat", "1", False),
            ("cat", "", True), ("", "", True),
        ]:
            env.update(PAGER=pager, NO_COLOR=no_color)
            run("bview -l diff", data=diff, stdout=slave, code=7 if "exit" in pager else 0)
            data = read_output(master)
            assert (b"\x1b[35mlet" in data) == color
            if not color:
                assert data == diff
        for no_color, term in (("1", "xterm"), ("", "dumb")):
            env.update(PAGER="cat; exit 7", NO_COLOR=no_color, TERM=term)
            assert run("bview", data=raw) == raw
            run("bview", data=raw, stdout=slave)
            assert read_output(master) == b"\\x1B[2J\\xFF\\x00\\x0D"
    finally:
        os.close(master)
        os.close(slave)
print("OK: idiff, bview, pipe, TTY, PAGER, NO_COLOR and exit status")
