#!/usr/bin/env python3
"""Critical Path Analysis for ps3_ftrace timeline.txt captures (stdlib only)."""

import argparse
import bisect
import os
import statistics
from collections import Counter, defaultdict

# ftrace kind enum (ps3_ftrace.h)
FT_SYSCALL        = 1
FT_USLEEP         = 2
FT_SPU_WAIT       = 3
FT_SPU_BUSY       = 4
FT_SEMA           = 5
FT_SEMA_GAVEUP    = 6
FT_DRAIN          = 7
FT_FLIP_FIFO      = 8
FT_FLIP_REQ       = 9
FT_PRESENT        = 10
FT_GPU_ENCODE     = 11
FT_GPU_WAIT       = 12
FT_READBACK       = 13
FT_GPU_EXEC       = 14
FT_HLE            = 15
FT_RSX_WAIT_GUEST = 16
FT_RT_WAIT_RSX    = 18
FT_RSX_WAIT_RT    = 19
FT_GPU_SUBMIT     = 20


def merge_intervals(iv):
    """Merge list of (a, b) into sorted disjoint intervals."""
    if not iv:
        return []
    iv = sorted((a, b) for a, b in iv if b > a)
    if not iv:
        return []
    out = [iv[0]]
    for a, b in iv[1:]:
        pa, pb = out[-1]
        if a <= pb:
            if b > pb:
                out[-1] = (pa, b)
        else:
            out.append((a, b))
    return out


def total_len(iv):
    return sum(b - a for a, b in iv)


def intersect_iv(A, B):
    """Intersection of two sorted disjoint interval lists."""
    res = []
    i = j = 0
    na, nb = len(A), len(B)
    while i < na and j < nb:
        a0, a1 = A[i]
        b0, b1 = B[j]
        lo = a0 if a0 > b0 else b0
        hi = a1 if a1 < b1 else b1
        if hi > lo:
            res.append((lo, hi))
        if a1 < b1:
            i += 1
        else:
            j += 1
    return res


def subtract_iv(A, B):
    """A minus B for sorted disjoint interval lists."""
    if not A or not B:
        return list(A)
    res = []
    j = 0
    nb = len(B)
    for a0, a1 in A:
        cur = a0
        while j < nb and B[j][1] <= cur:
            j += 1
        k = j
        while k < nb and B[k][0] < a1:
            if B[k][0] > cur:
                res.append((cur, B[k][0]))
            if B[k][1] > cur:
                cur = B[k][1]
            if cur >= a1:
                break
            k += 1
        if cur < a1:
            res.append((cur, a1))
    return res


def clip_spans(sorted_spans, starts, f0, f1):
    """Slice list of spans overlapping [f0, f1]. Expects sorted_spans sorted by t0."""
    # Look back slightly for spans starting before f0 (up to 500ms back is plenty, or full scan window)
    # Using a conservative 2s lookback for normal gameplay spans.
    lo = bisect.bisect_left(starts, f0 - 2_000_000.0)
    hi = bisect.bisect_right(starts, f1)
    out = []
    for i in range(lo, hi):
        t0, t1, who, a, b = sorted_spans[i]
        if t1 > f0 and t0 < f1:
            out.append((max(t0, f0), min(t1, f1), who, a, b))
    return out


def pct(vals, p):
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = (len(s) - 1) * p / 100.0
    lo = int(idx)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (idx - lo)


def render_gantt(title, f0, f1, by_kind, tmap, width=72):
    dt_us = f1 - f0
    if dt_us <= 0:
        return ""
    step = dt_us / width

    def fill(row, ivs, ch):
        for a, b in ivs:
            c0 = max(0, min(width - 1, int((a - f0) / step)))
            c1 = max(c0 + 1, min(width, int((b - f0 + step - 1e-6) / step)))
            for c in range(c0, c1):
                if row[c] == " ":
                    row[c] = ch

    def fill_override(row, ivs, ch):
        for a, b in ivs:
            c0 = max(0, min(width - 1, int((a - f0) / step)))
            c1 = max(c0 + 1, min(width, int((b - f0 + step - 1e-6) / step)))
            for c in range(c0, c1):
                row[c] = ch

    lines = [f"**{title}** (`{dt_us/1000.0:.2f} ms`, 1 col = `{dt_us/1000.0/width:.2f} ms`)"]
    lines.append("```text")
    hdr_ticks = "".join(
        f"{int(round(i * dt_us / 1000.0 / 4)):<18d}" if i < 4 else f"{dt_us/1000.0:.1f}ms"
        for i in range(5)
    )
    lines.append(f"{'Lane':14s} |{hdr_ticks}")
    lines.append("-" * 15 + "+" + "-" * width)

    def iv_of(k, pred=None):
        return [(s[0], s[1]) for s in by_kind[k] if (pred is None or pred(s))]

    # RSX Walker lane (mutually exclusive priority for visual clarity)
    rsx = [" "] * width
    fill_override(rsx, merge_intervals(iv_of(FT_RSX_WAIT_GUEST, lambda s: (s[4] & 3) == 0)), "g")  # wait guest
    fill_override(rsx, merge_intervals(iv_of(FT_RSX_WAIT_GUEST, lambda s: (s[4] & 1) != 0)), "J")  # JTS park
    fill_override(rsx, merge_intervals(iv_of(FT_RSX_WAIT_GUEST, lambda s: (s[4] & 2) != 0)), "S")  # sema
    fill_override(rsx, merge_intervals(iv_of(FT_SEMA)), "S")
    fill_override(rsx, merge_intervals(iv_of(FT_RSX_WAIT_RT)), "R")
    fill_override(rsx, merge_intervals(iv_of(FT_GPU_WAIT, lambda s: s[3] == 2)), "F")
    fill_override(rsx, merge_intervals(iv_of(FT_DRAIN)), "#")
    lines.append(f"{'RSX Walker':14s} |{''.join(rsx)}|")

    # Render Thread lane
    rt = [" "] * width
    fill_override(rt, merge_intervals(iv_of(FT_RT_WAIT_RSX)), ".")
    fill_override(rt, merge_intervals(iv_of(FT_GPU_ENCODE)), "E")
    fill_override(rt, merge_intervals(iv_of(FT_GPU_WAIT, lambda s: s[3] == 1)), "P")
    fill_override(rt, merge_intervals(iv_of(FT_GPU_WAIT, lambda s: s[3] == 2)), "F")
    lines.append(f"{'Render Thread':14s} |{''.join(rt)}|")

    # GPU lane
    gpu = [" "] * width
    fill(gpu, merge_intervals(iv_of(FT_GPU_EXEC)), "G")
    for s in by_kind[FT_GPU_SUBMIT]:
        c = max(0, min(width - 1, int((s[0] - f0) / step)))
        gpu[c] = "^" if gpu[c] == " " else gpu[c]
    lines.append(f"{'GPU':14s} |{''.join(gpu)}|")

    # SPU lanes (up to 6)
    spu_ids = sorted(set(s[2] for s in by_kind[FT_SPU_BUSY]))
    for sid in spu_ids[:6]:
        row = [" "] * width
        fill(row, merge_intervals(iv_of(FT_SPU_BUSY, lambda s, _id=sid: s[2] == _id)), "s")
        lines.append(f"{f'SPU {sid}':14s} |{''.join(row)}|")

    lines.append("Legend: RSX `#`=drain `g`=wait_guest `J`=JTS_park `S`=sema `R`=wait_RT `F`=fence")
    lines.append("        RT  `E`=GPU_encode `P`=Present_wait `.`=wait_RSX | GPU `G`=exec `^`=submit | SPU `s`=busy")
    lines.append("```")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("capture", help="Capture directory containing timeline.txt")
    ap.add_argument("--out", help="Output Markdown path (default: <capture>/critical_path.md)")
    ap.add_argument("--min-t", type=float, default=85.0, help="Start time (s) for steady batting filter")
    args = ap.parse_args()

    tp = os.path.join(args.capture, "timeline.txt")
    out_path = args.out or os.path.join(args.capture, "critical_path.md")

    header = ""
    tmap = {}
    spans_by_kind = defaultdict(list)
    flips = []
    kind_counts = Counter()

    with open(tp, "r", encoding="utf-8", errors="replace") as f:
        for ln in f:
            if ln.startswith("#"):
                header = ln.strip()
                continue
            if ln.startswith("T "):
                parts = ln.strip().split(" ", 2)
                if len(parts) == 3:
                    tmap[int(parts[1])] = parts[2]
                continue
            parts = ln.strip().split()
            if len(parts) < 6:
                continue
            k = int(parts[0])
            who = int(parts[1])
            a = int(parts[2], 16)
            b = int(parts[3], 16)
            t0 = float(parts[4])
            t1 = float(parts[5])
            kind_counts[k] += 1
            if k == FT_FLIP_REQ:
                flips.append((t0, who, a, b))
            else:
                spans_by_kind[k].append((t0, t1, who, a, b))

    flips.sort(key=lambda x: x[0])
    starts_by_kind = {}
    for k in list(spans_by_kind.keys()):
        spans_by_kind[k].sort(key=lambda x: x[0])
        starts_by_kind[k] = [x[0] for x in spans_by_kind[k]]

    def analyze_frames(frame_list):
        acc = defaultdict(float)
        acc_crit_spu = defaultdict(float)
        acc_par_spu = defaultdict(float)
        acc_all_spu = defaultdict(float)
        acc_spu_runs = Counter()
        flip_callers = Counter()
        dts = []
        rt_stall_frames = 0
        gpu_utils = []
        q_delays = []
        per_frame = []

        for f0, f1, who_flip in frame_list:
            dt = f1 - f0
            if dt <= 0:
                continue
            dts.append(dt / 1000.0)
            flip_callers[who_flip] += 1

            bk = {}
            for k in (FT_DRAIN, FT_PRESENT, FT_GPU_ENCODE, FT_GPU_WAIT, FT_READBACK, FT_GPU_EXEC,
                      FT_SEMA, FT_SPU_BUSY, FT_RSX_WAIT_GUEST, FT_RT_WAIT_RSX, FT_RSX_WAIT_RT, FT_GPU_SUBMIT):
                bk[k] = clip_spans(spans_by_kind[k], starts_by_kind.get(k, []), f0, f1) if k in spans_by_kind else []

            # Union intervals in this frame
            drain_iv = merge_intervals([(s[0], s[1]) for s in bk[FT_DRAIN]])
            wait_rt_iv = merge_intervals([(s[0], s[1]) for s in bk[FT_RSX_WAIT_RT]])
            fence_iv = merge_intervals([(s[0], s[1]) for s in bk[FT_GPU_WAIT] if s[3] == 2])
            sema_iv = merge_intervals(
                [(s[0], s[1]) for s in bk[FT_SEMA]] +
                [(s[0], s[1]) for s in bk[FT_RSX_WAIT_GUEST] if (s[4] & 2) != 0]
            )
            jts_iv = merge_intervals([(s[0], s[1]) for s in bk[FT_RSX_WAIT_GUEST] if (s[4] & 1) != 0])
            wguest_iv = merge_intervals([(s[0], s[1]) for s in bk[FT_RSX_WAIT_GUEST] if (s[4] & 3) == 0])
            spu_union_iv = merge_intervals([(s[0], s[1]) for s in bk[FT_SPU_BUSY]])

            # Mutually exclusive RSX/Flip critical path partition summing to 100% of [f0, f1]
            used = []
            def take(iv):
                nonlocal used
                rem = subtract_iv(iv, used)
                used = merge_intervals(used + rem)
                return rem

            c_drain = take(drain_iv)
            c_wait_rt = take(wait_rt_iv)
            c_fence = take(fence_iv)
            c_sema = take(sema_iv)
            c_jts = take(jts_iv)
            c_wguest = take(wguest_iv)
            c_wguest_spu = intersect_iv(c_wguest, spu_union_iv)
            c_wguest_ppu = subtract_iv(c_wguest, spu_union_iv)
            c_gap = subtract_iv([(f0, f1)], used)
            c_gap_spu = intersect_iv(c_gap, spu_union_iv)
            c_gap_ppu = subtract_iv(c_gap, spu_union_iv)

            acc["drain"] += total_len(c_drain)
            acc["wait_rt"] += total_len(c_wait_rt)
            acc["fence"] += total_len(c_fence)
            acc["sema"] += total_len(c_sema)
            acc["jts"] += total_len(c_jts)
            acc["wguest_spu"] += total_len(c_wguest_spu)
            acc["wguest_ppu"] += total_len(c_wguest_ppu)
            acc["gap_spu"] += total_len(c_gap_spu)
            acc["gap_ppu"] += total_len(c_gap_ppu)
            if total_len(wait_rt_iv) > 0:
                rt_stall_frames += 1

            # SPU critical vs parallel classification (per workload image_id, wid)
            crit_zone = merge_intervals(c_jts + c_wguest + c_gap)
            spu_thread_tot = 0.0
            for t0, t1, sid, img_id, wid in bk[FT_SPU_BUSY]:
                spu_thread_tot += (t1 - t0)
                key = (img_id, wid)
                acc_all_spu[key] += (t1 - t0)
                acc_spu_runs[key] += 1
                ov_crit = total_len(intersect_iv([(t0, t1)], crit_zone))
                ov_par = total_len(intersect_iv([(t0, t1)], drain_iv))
                acc_crit_spu[key] += ov_crit
                acc_par_spu[key] += ov_par
            acc["spu_thread_ms"] += spu_thread_tot
            acc["spu_union_ms"] += total_len(spu_union_iv)
            acc["spu_union_crit"] += total_len(intersect_iv(spu_union_iv, crit_zone))
            acc["spu_union_par"] += total_len(intersect_iv(spu_union_iv, drain_iv))

            # Render thread lane
            rt_enc = merge_intervals([(s[0], s[1]) for s in bk[FT_GPU_ENCODE]])
            rt_pres_wait = merge_intervals([(s[0], s[1]) for s in bk[FT_GPU_WAIT] if s[3] == 1])
            rt_wait_rsx = merge_intervals([(s[0], s[1]) for s in bk[FT_RT_WAIT_RSX]])
            acc["rt_enc"] += total_len(rt_enc)
            acc["rt_pres_wait"] += total_len(rt_pres_wait)
            acc["rt_wait_rsx"] += total_len(rt_wait_rsx)
            acc["pres_tot"] += total_len(merge_intervals([(s[0], s[1]) for s in bk[FT_PRESENT]]))

            # GPU lane
            gpu_iv = merge_intervals([(s[0], s[1]) for s in bk[FT_GPU_EXEC]])
            gpu_busy = total_len(gpu_iv)
            acc["gpu_exec"] += gpu_busy
            acc["gpu_idle"] += max(0.0, dt - gpu_busy)
            gpu_utils.append(100.0 * gpu_busy / dt)

            # Submit -> GPU exec start queueing delay
            subs = [s[0] for s in bk[FT_GPU_SUBMIT]]
            for gs0, gs1 in gpu_iv:
                for sub in subs:
                    if sub <= gs0 and gs0 - sub < 20_000.0:
                        q_delays.append((gs0 - sub) / 1000.0)
                        break

            per_frame.append((dt / 1000.0, f0, f1, bk))

        n = len(per_frame)
        return {
            "n": n, "dts": dts, "acc": acc, "rt_stall_frames": rt_stall_frames,
            "gpu_utils": gpu_utils, "q_delays": q_delays,
            "acc_crit_spu": acc_crit_spu, "acc_par_spu": acc_par_spu,
            "acc_all_spu": acc_all_spu, "acc_spu_runs": acc_spu_runs,
            "flip_callers": flip_callers, "per_frame": per_frame,
        }

    # Filter batting frames (steady gameplay after min_t) and all gameplay frames
    all_frames = []
    bat_frames = []
    for i in range(len(flips) - 1):
        f0, who, _, _ = flips[i]
        f1 = flips[i + 1][0]
        dt_ms = (f1 - f0) / 1000.0
        if dt_ms < 5.0 or dt_ms > 100.0:
            continue
        drains = clip_spans(spans_by_kind[FT_DRAIN], starts_by_kind.get(FT_DRAIN, []), f0, f1)
        if not drains:
            continue
        all_frames.append((f0, f1, who))
        if f0 >= args.min_t * 1e6 and 10.0 <= dt_ms <= 22.0:
            bat_frames.append((f0, f1, who))

    bat = analyze_frames(bat_frames)
    if bat["n"] == 0:
        bat = analyze_frames(all_frames)
        scope_label = "Todos os frames de gameplay (fallback)"
    else:
        scope_label = f"Batting estável (t ≥ {args.min_t:.0f}s, 10–22 ms)"

    n = max(1, bat["n"])
    mean_dt = statistics.mean(bat["dts"]) if bat["dts"] else 0.0
    med_dt = statistics.median(bat["dts"]) if bat["dts"] else 0.0
    p95_dt = pct(bat["dts"], 95)
    acc = bat["acc"]

    def row(label, us_sum):
        ms = us_sum / n / 1000.0
        share = (100.0 * ms / mean_dt) if mean_dt > 0 else 0.0
        return f"| {label} | **{ms:.2f} ms** | {share:.1f}% |"

    lines = []
    lines.append(f"# Critical Path Analysis: `{os.path.basename(os.path.normpath(args.capture))}`")
    lines.append("")
    lines.append(f"- **Header**: `{header}`")
    lines.append(f"- **Escopo analisado**: {scope_label} — **{bat['n']} frames**")
    lines.append(f"- **Frame time**: mean **{mean_dt:.2f} ms** ({1000.0/mean_dt if mean_dt else 0:.1f} FPS) | median **{med_dt:.2f} ms** ({1000.0/med_dt if med_dt else 0:.1f} FPS) | p95 **{p95_dt:.2f} ms**")
    lines.append("- **Span counts**: " + ", ".join(f"k{k}={v}" for k, v in sorted(kind_counts.items())))
    lines.append("")

    lines.append("## 1. Partição Exclusiva do Caminho Crítico (soma = 100% do frame)")
    lines.append("| Segmento no caminho crítico (RSX/Flip) | Média / frame | % do frame |")
    lines.append("| --- | ---: | ---: |")
    lines.append(row("`RSX FIFO drain` (executando comandos)", acc["drain"]))
    lines.append(row("`RSX esperando SPU (JTS park)` (crítico)", acc["jts"]))
    lines.append(row("`RSX esperando Guest — SPU ativo` (kick pendente)", acc["wguest_spu"]))
    lines.append(row("`RSX esperando Guest — somente PPU` (sem SPU ativo)", acc["wguest_ppu"]))
    lines.append(row("`RSX esperando Render Thread` (`d3d12_rt_wait_idle`)", acc["wait_rt"]))
    lines.append(row("`RSX esperando GPU fence` (fila de frames)", acc["fence"]))
    lines.append(row("`RSX esperando Semáforo` (`ACQUIRE`)", acc["sema"]))
    lines.append(row("`Gap/transição — SPU ativo` (fora de wait/drain)", acc["gap_spu"]))
    lines.append(row("`Gap/transição — somente PPU` (fora de wait/drain)", acc["gap_ppu"]))
    total_ms = sum(acc[k] for k in ("drain", "jts", "wguest_spu", "wguest_ppu", "wait_rt", "fence", "sema", "gap_spu", "gap_ppu")) / n / 1000.0
    lines.append(f"| **TOTAL** | **{total_ms:.2f} ms** | **{(100.0*total_ms/mean_dt if mean_dt else 0):.1f}%** |")
    lines.append("")

    lines.append("## 2. Uso e Esperas por Lane (5 perspectivas)")
    lines.append(f"- **SPU (soma das 6 SPUs)**: `{acc['spu_thread_ms']/n/1000.0:.2f} ms/f` thread-time | `{acc['spu_union_ms']/n/1000.0:.2f} ms/f` wall-clock union")
    lines.append(f"  - **SPU crítico** (sobreposto a JTS/wait_guest/gap): **`{acc['spu_union_crit']/n/1000.0:.2f} ms/f`**")
    lines.append(f"  - **SPU paralelo** (sobreposto a `RSX_drain` — não bloqueia renderização): **`{acc['spu_union_par']/n/1000.0:.2f} ms/f`**")
    lines.append(f"- **Render Thread**: `GPU_enc={acc['rt_enc']/n/1000.0:.2f} ms/f` | `Present_wait={acc['rt_pres_wait']/n/1000.0:.2f} ms/f` | **`RT esperando RSX={acc['rt_wait_rsx']/n/1000.0:.2f} ms/f`** | frames em que RT travou o RSX: **{bat['rt_stall_frames']}/{bat['n']} ({100.0*bat['rt_stall_frames']/n:.1f}%)**")
    lines.append(f"- **GPU**: `GPU_exec={acc['gpu_exec']/n/1000.0:.2f} ms/f` (**{statistics.mean(bat['gpu_utils']) if bat['gpu_utils'] else 0:.1f}% util**) | **`GPU ociosa esperando comandos={acc['gpu_idle']/n/1000.0:.2f} ms/f`** | fila `submit→exec`: `{(statistics.mean(bat['q_delays']) if bat['q_delays'] else 0):.2f} ms` avg")
    callers_str = ", ".join(f"T{tid} ({tmap.get(tid, '?')}): {cnt}" for tid, cnt in bat["flip_callers"].most_common(5))
    lines.append(f"- **Thread PPU chamadora de `FLIP_REQ`**: {callers_str}")
    lines.append("")

    if bat["acc_all_spu"]:
        lines.append("## 3. Workloads SPU: Crítico vs Paralelo (por `image_id, wid`)")
        lines.append("| `image_id` | `wid` | Runs/f | Total thread-ms/f | Crítico (fora do drain) | Paralelo (sobreposto ao drain) | % crítico |")
        lines.append("| --- | --- | ---: | ---: | ---: | ---: | ---: |")
        for key, tot_us in sorted(bat["acc_all_spu"].items(), key=lambda kv: kv[1], reverse=True)[:12]:
            img_id, wid = key
            runs_f = bat["acc_spu_runs"][key] / n
            tot_ms = tot_us / n / 1000.0
            cr_ms = bat["acc_crit_spu"][key] / n / 1000.0
            pa_ms = bat["acc_par_spu"][key] / n / 1000.0
            cpct = 100.0 * cr_ms / tot_ms if tot_ms > 0 else 0.0
            lines.append(f"| `{img_id}` | `0x{wid:x}` | {runs_f:.2f} | {tot_ms:.2f} | **{cr_ms:.2f}** | {pa_ms:.2f} | {cpct:.0f}% |")
        lines.append("")

    # Gantt swimlanes: median frame and p95 slow frame
    if bat["per_frame"]:
        sorted_pf = sorted(bat["per_frame"], key=lambda x: x[0])
        med_pf = sorted_pf[len(sorted_pf) // 2]
        p95_pf = sorted_pf[min(len(sorted_pf) - 1, int(len(sorted_pf) * 0.95))]
        lines.append("## 4. Swimlanes ASCII (Caminho Crítico por Frame)")
        lines.append(render_gantt("Frame Mediano", med_pf[1], med_pf[2], med_pf[3], tmap))
        lines.append("")
        lines.append(render_gantt("Frame P95 (mais lento)", p95_pf[1], p95_pf[2], p95_pf[3], tmap))
        lines.append("")

    report = "\n".join(lines) + "\n"
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(report)
    print(f"Wrote {out_path}\n")
    # Print concise executive summary to stdout (skip huge swimlanes)
    print("\n".join(lines[:42]))


if __name__ == "__main__":
    main()
