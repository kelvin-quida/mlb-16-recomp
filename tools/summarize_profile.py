"""Export guest frame times and report where slow frames spent time."""

import argparse
import bisect
import csv
from collections import defaultdict
from pathlib import Path
from statistics import mean, median


FLIP_REQUEST = 9
FLIP_FIFO = 8
SPAN_NAMES = {
    1: "PPU syscall",
    2: "PPU usleep",
    3: "SPU channel wait",
    4: "SPU work",
    5: "RSX semaphore",
    6: "RSX semaphore timeout",
    7: "RSX FIFO drain",
    10: "Host present",
    11: "GPU encode",
    12: "GPU wait",
    13: "GPU readback",
    14: "GPU exec",
    15: "PPU HLE",
}


def records(timeline):
    with timeline.open(encoding="ascii", errors="replace") as trace:
        for line in trace:
            if line.startswith(("#", "T ")):
                continue
            kind, thread, arg, site, begin, end = line.split()
            yield int(kind), int(thread), int(arg, 16), int(site, 16), float(begin), float(end)


def percentile(values, percent):
    index = (len(values) - 1) * percent / 100
    lo = int(index)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (index - lo)


def frame_stats(label, times):
    intervals = sorted((b - a) / 1000 for a, b in zip(times, times[1:]))
    if not intervals:
        print(f"{label}: fewer than two events.")
        return
    fps = 1000 / mean(intervals)
    above = [sum(ms > limit for ms in intervals) for limit in (20, 34, 50)]
    print(f"{label}: {fps:.2f} FPS over {len(intervals)} intervals; "
          f"median/p95/p99/max {median(intervals):.2f}/{percentile(intervals, 95):.2f}/"
          f"{percentile(intervals, 99):.2f}/{intervals[-1]:.2f} ms; "
          f">20/34/50 ms: {'/'.join(map(str, above))}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("timeline", type=Path)
    parser.add_argument("--start", type=float, default=0, help="first second on the trace clock")
    parser.add_argument("--end", type=float, default=float("inf"), help="last second")
    parser.add_argument("--csv", type=Path, help="write per-frame times and overlapping spans")
    args = parser.parse_args()
    if not 0 <= args.start < args.end:
        parser.error("expected 0 <= --start < --end")

    with args.timeline.open(encoding="ascii") as trace:
        print(trace.readline().strip())
    start, end = args.start * 1e6, args.end * 1e6
    events = defaultdict(list)
    active_spans = set()
    for kind, _, _, _, at, finish in records(args.timeline):
        if kind in (FLIP_REQUEST, FLIP_FIFO, 10) and start <= at <= end:
            events[kind].append(at)
        if kind in SPAN_NAMES and at < end and finish > start:
            active_spans.add(SPAN_NAMES[kind])
    for kind, label in ((FLIP_REQUEST, "Guest flip requests"), (FLIP_FIFO, "RSX FIFO flips"),
                        (10, "Host present markers")):
        frame_stats(label, sorted(events[kind]))

    flips = sorted(events[FLIP_REQUEST])
    if len(flips) < 2:
        return
    durations = [(b - a) / 1000 for a, b in zip(flips, flips[1:])]
    overlaps = [defaultdict(float) for _ in durations]
    slowest = sorted(range(len(durations)), key=durations.__getitem__, reverse=True)[:10]
    slow_frames = set(slowest)
    callsites = defaultdict(float)
    for kind, thread, arg, site, begin, finish in records(args.timeline):
        if kind not in SPAN_NAMES or finish <= flips[0] or begin >= flips[-1]:
            continue
        first = max(0, bisect.bisect_right(flips, begin) - 1)
        last = min(len(durations), bisect.bisect_left(flips, finish))
        for i in range(first, last):
            ms = (min(finish, flips[i + 1]) - max(begin, flips[i])) / 1000
            overlaps[i][SPAN_NAMES[kind]] += ms
            if i in slow_frames and kind in (1, 15):
                callsites[SPAN_NAMES[kind], thread, arg, site] += ms

    if args.csv:
        with args.csv.open("w", newline="", encoding="utf-8") as output:
            writer = csv.writer(output)
            writer.writerow(["start_s", "flip_ms", *[f"{name} (ms)" for name in SPAN_NAMES.values()]])
            for at, ms, row in zip(flips, durations, overlaps):
                writer.writerow([f"{at / 1e6:.6f}", f"{ms:.3f}",
                                 *[f"{row[name]:.3f}" if name in active_spans else ""
                                   for name in SPAN_NAMES.values()]])
    print("\nPer-frame span costs across all guest flip intervals (can overlap across threads):")
    for name in SPAN_NAMES.values():
        if name not in active_spans:
            continue
        vals = sorted(row[name] for row in overlaps)
        print(f"  {name:24s}  mean {mean(vals):6.2f}  median {median(vals):6.2f}  "
              f"p95 {percentile(vals, 95):6.2f}  max {vals[-1]:7.2f} ms")
    print("\nSlowest guest flip intervals (span times can overlap across threads):")
    for i in slowest:
        row = overlaps[i]
        details = ", ".join(f"{k} {row[k]:.1f} ms" for k in
                            ("SPU work", "SPU channel wait", "RSX FIFO drain", "RSX semaphore",
                             "RSX semaphore timeout", "GPU encode", "GPU wait", "GPU readback",
                             "GPU exec") if k in active_spans)
        print(f"  {flips[i] / 1e6:8.3f} s  {durations[i]:7.2f} ms  {details}")
    print("\nPPU call sites with the most overlap across these intervals (summed across threads):")
    for (name, thread, arg, site), ms in sorted(callsites.items(), key=lambda item: -item[1])[:10]:
        print(f"  {name}, thread {thread}, id 0x{arg:x}, LR 0x{site:x}: {ms:.2f} ms")


if __name__ == "__main__":
    main()
