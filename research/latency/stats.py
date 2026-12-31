"""Summarize JSON Lines produced by measure.py in milliseconds."""
from collections import defaultdict
import json
import math
from statistics import median
import sys

samples = defaultdict(lambda: defaultdict(list))
for line in sys.stdin:
    record = json.loads(line)
    group = samples[record["case"], record["engine"]]
    for key, value in record["ns"].items():
        group[key].extend(value if isinstance(value, list) else [value])
for (case, engine), fields in samples.items():
    print(case, engine)
    for key, points in fields.items():
        p90 = sorted(points)[math.ceil(.9 * len(points)) - 1]
        print(f"  {key:26s} n={len(points):3d} p50={median(points)/1e6:8.3f} p90={p90/1e6:8.3f}")
