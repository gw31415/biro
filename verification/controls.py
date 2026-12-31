"""Remove only the expected decoration sequences for byte comparisons."""
import re

SGR = re.compile(rb"\x1b\[[0-9;]+m")
OLD, NEW, END = (b"\x1b[1\\", b"\x1b[2\\", b"\x1b[0\\")
CVT = re.compile(rb"\x1b\[(?:[1-9]|[1-5][0-9]|6[0-4])Y")


def plain_diff(output):
    """Validate PTX order, row signs and CVT positions before removing SGR."""
    if OLD not in output:
        return SGR.sub(b"", output)
    plain = bytearray()
    side = None
    for row in output.splitlines(keepends=True):
        if row.startswith(OLD) and side is None:
            side, row = b"-", row[len(OLD):]
        elif row.startswith(NEW) and side == b"-":
            side, row = b"+", row[len(NEW):]
        if side:
            gap = CVT.match(row)
            if gap:
                row = row[gap.end():]
        end = row.removesuffix(b"\n").removesuffix(b"\r")
        closing = side == b"+" and end.endswith(END)
        if closing:
            row = end[:-len(END)] + row[len(end):]
        row = SGR.sub(b"", row)
        if side and not row.startswith(side):
            raise ValueError("unexpected line in PTX block")
        if closing:
            side = None
        plain.extend(row)
    if side:
        raise ValueError("unterminated PTX block")
    return bytes(plain)
