"""Generate a comprehensive multi-layer Markdown profiling report from a capture directory."""

import argparse
import bisect
import csv
import glob
import os
import re
import shutil
import subprocess
from collections import Counter, defaultdict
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


def pct(values, p):
    if not values:
        return 0.0
    s = sorted(values)
    idx = (len(s) - 1) * p / 100.0
    lo = int(idx)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (idx - lo)


def fmt_stats(values, unit="ms"):
    if not values:
        return "n/a"
    return (f"mean {mean(values):.2f} / med {median(values):.2f} / "
            f"p95 {pct(values, 95):.2f} / max {max(values):.2f} {unit}")


def classify_symbol(sym, src=""):
    low = (sym + " " + src).lower()
    if sym.startswith("func_") and len(sym) >= 13:
        return "PPU Lifted Guest"
    if "edge_hle" in low or "edge_" in low:
        return "Edge HLE"
    if sym.startswith("spu_") and any(c in sym for c in "0123456789") and ("recomp" in low or "jobmod" in low):
        return "SPU Lifted Guest"
    if any(k in low for k in ("rsx_d3d12", "d3d12_", "rsx_vp_", "rsx_fp_", "rsx_dxbc", "rsx_pso", "gf_upload", "render_frame", "vp_tex", "off_rt")):
        return "RSX D3D12 Backend"
    if any(k in low for k in ("cellgcm", "gcm_", "rsx_process", "fifo")):
        return "GCM FIFO Walker"
    if any(k in low for k in ("spurs", "spu_coh", "spu_lockline", "spu_dma", "spu_mfc", "spu_ch", "spu_interp", "spu_dispatch")):
        return "SPURS / SPU Runtime / Coherency"
    if any(k in low for k in ("ppu_loader", "ppu_hle", "ppu_sysprx", "ppu_fs", "lv2_", "sys_", "cell", "vm_", "iso_vfs")):
        return "Runtime / Loader / HLE"
    if any(k in low for k in ("ntdll", "kernel", "ucrtbase", "amd", "nv", "d3d12", "dxgi")):
        return "Host OS / Driver / Idle"
    return "Other / Unresolved"


def load_nid_map(root: Path):
    m = {}
    p = root / "generated" / "ppu_hle_nids.cpp"
    if p.exists():
        txt = p.read_text(errors="ignore")
        for mm in re.finditer(r'0x([0-9a-fA-F]+)u?,\s*"([^"]+)"', txt):
            m[int(mm.group(1), 16)] = mm.group(2)
    return m


def load_ppu_func_table(root: Path):
    entries = []
    tbl = root / "recompiled" / "ppu_recomp_table.cpp"
    if tbl.exists():
        txt = tbl.read_text(errors="ignore")
        for mm in re.finditer(r'\{\s*0x([0-9a-fA-F]+)ULL,\s*(func_[0-9a-fA-F]+)', txt):
            entries.append((int(mm.group(1), 16), mm.group(2)))
        entries.sort()
    return entries


def resolve_guest_lr(lr: int, func_table, loc_cache, root: Path):
    if not func_table or lr == 0:
        return f"0x{lr:08X}"
    addrs = [a for a, _ in func_table]
    i = bisect.bisect_right(addrs, lr) - 1
    if i < 0:
        return f"0x{lr:08X}"
    fn_addr, fn_name = func_table[i]
    off = lr - fn_addr
    if off > 0x20000:
        return f"0x{lr:08X}"
    label = f"{fn_name}+0x{off:X}"
    if lr in loc_cache:
        return f"{label} ({loc_cache[lr]})" if loc_cache[lr] else label
    # Search nearest loc_XXXXXXXX <= lr inside recompiled if quick
    loc_cache[lr] = ""
    return label


def find_basic_blocks_for_lrs(target_lrs, root: Path):
    """Best-effort single pass over recompiled/*.cpp to find exact loc_XXXXXXXX labels near hot LRs."""
    if not target_lrs:
        return {}
    need = {f"0x{lr:08X}": lr for lr in target_lrs}
    found = {}
    re_loc = re.compile(r'^(loc_[0-9A-Fa-f]+):')
    re_lr = re.compile(r'ctx->lr\s*=\s*(0x[0-9A-Fa-f]+)')
    for p in sorted(glob.glob(str(root / "recompiled" / "ppu_recomp_*.cpp"))):
        if len(found) == len(need):
            break
        cur_func = ""
        cur_loc = ""
        with open(p, "r", errors="ignore") as f:
            for line in f:
                s = line.strip()
                if s.startswith("void func_"):
                    cur_func = s.split("(")[0].replace("void ", "")
                    cur_loc = cur_func
                else:
                    ml = re_loc.match(s)
                    if ml:
                        cur_loc = ml.group(1)
                if "ctx->lr =" in s:
                    m2 = re_lr.search(s)
                    if m2:
                        val = int(m2.group(1), 16)
                        if val in target_lrs and val not in found:
                            found[val] = (cur_func, cur_loc, Path(p).name)
    return found


def parse_map_file(map_path: Path):
    """Parse MSVC/lld-link .map file into sorted (rva, symbol, obj)."""
    if not map_path.exists():
        return [], []
    base = 0
    syms = []
    re_base = re.compile(r'Preferred load address is ([0-9A-Fa-f]+)')
    re_sym = re.compile(r'^\s*[0-9A-Fa-f]+:[0-9A-Fa-f]+\s+(\S+)\s+([0-9A-Fa-f]{8,16})\s+[f ]\s*(.*)$')
    with map_path.open("r", errors="ignore") as f:
        for line in f:
            if base == 0:
                mb = re_base.search(line)
                if mb:
                    base = int(mb.group(1), 16)
                    continue
            ms = re_sym.match(line)
            if ms:
                name, addr_hex, tail = ms.group(1), ms.group(2), ms.group(3).strip()
                addr = int(addr_hex, 16)
                rva = addr - base if base and addr >= base else addr
                if 0 < rva < 0x40000000:
                    syms.append((rva, name, tail))
    syms.sort(key=lambda x: x[0])
    rvas = [x[0] for x in syms]
    return rvas, syms


def symbolize_rvas(unique_rvas, exe_path: Path):
    """Return dict rva -> (func, src_or_obj, offset)."""
    res = {}
    if not unique_rvas:
        return res
    pdb_path = exe_path.with_suffix(".pdb")
    map_path = exe_path.with_suffix(".map")
    llvm_sym = shutil.which("llvm-symbolizer") or shutil.which("llvm-symbolizer.exe")
    if pdb_path.exists() and llvm_sym:
        try:
            inp = "\n".join(f"0x{r:x}" for r in unique_rvas) + "\n"
            proc = subprocess.run(
                [llvm_sym, f"--obj={exe_path}", "--relative-address", "--no-inlines", "--output-style=GNU"],
                input=inp, text=True, capture_output=True, timeout=60
            )
            if proc.returncode == 0:
                lines = [ln.strip() for ln in proc.stdout.splitlines()]
                # GNU style emits 2 lines per address: func\nfile:line
                if len(lines) >= 2 * len(unique_rvas):
                    for i, rva in enumerate(unique_rvas):
                        fn = lines[2 * i]
                        src = lines[2 * i + 1]
                        if fn and fn != "??":
                            res[rva] = (fn, src, 0)
        except Exception:
            pass
    # Fallback / fill unresolved (or missing source info) from .map
    unresolved = [r for r in unique_rvas if r not in res or res[r][1] in ("", "??:0", "??:?")]
    if unresolved and map_path.exists():
        rvas_idx, syms = parse_map_file(map_path)
        for rva in unresolved:
            i = bisect.bisect_right(rvas_idx, rva) - 1
            if i >= 0:
                base_rva, name, obj = syms[i]
                if rva not in res or res[rva][0] in ("", "??"):
                    res[rva] = (name, obj, rva - base_rva)
                else:
                    fn, src, _ = res[rva]
                    res[rva] = (fn, obj if src in ("", "??:0", "??:?") else src, rva - base_rva)
    return res


def parse_timeline(timeline: Path):
    if not timeline.exists():
        return None
    header = ""
    tnames = {}
    flips = []
    presents = []
    span_totals = defaultdict(float)
    span_counts = defaultdict(int)
    per_thread = defaultdict(lambda: defaultdict(float))
    active_spans = set()
    all_spans = []
    with timeline.open("r", errors="replace") as f:
        header = f.readline().strip()
        for line in f:
            if line.startswith("#"):
                continue
            if line.startswith("T "):
                p = line.split(None, 2)
                tnames[int(p[1])] = p[2].strip() if len(p) > 2 else f"tid_{p[1]}"
                continue
            parts = line.split()
            if len(parts) < 6:
                continue
            kind = int(parts[0])
            thr = int(parts[1])
            arg = int(parts[2], 16)
            site = int(parts[3], 16)
            b = float(parts[4])
            e = float(parts[5])
            if kind == FLIP_REQUEST:
                flips.append(b)
            elif kind == 10:
                presents.append(b)
            if kind in SPAN_NAMES:
                name = SPAN_NAMES[kind]
                dur_ms = (e - b) / 1000.0
                active_spans.add(name)
                span_totals[name] += dur_ms
                span_counts[name] += 1
                per_thread[thr][name] += dur_ms
                all_spans.append((kind, thr, arg, site, b, e))
    flips.sort()
    presents.sort()
    durations = [(b - a) / 1000.0 for a, b in zip(flips, flips[1:])]
    overlaps = [defaultdict(float) for _ in durations]
    lr_costs = defaultdict(float)
    lr_counts = defaultdict(int)
    if len(flips) >= 2:
        for kind, thr, arg, site, b, e in all_spans:
            if kind in (1, 2, 15) and site:
                lr_costs[(SPAN_NAMES[kind], thr, arg, site)] += (e - b) / 1000.0
                lr_counts[(SPAN_NAMES[kind], thr, arg, site)] += 1
            if e <= flips[0] or b >= flips[-1]:
                continue
            first = max(0, bisect.bisect_right(flips, b) - 1)
            last = min(len(durations), bisect.bisect_left(flips, e))
            nm = SPAN_NAMES[kind]
            for i in range(first, last):
                overlaps[i][nm] += (min(e, flips[i + 1]) - max(b, flips[i])) / 1000.0
    return {
        "header": header,
        "tnames": tnames,
        "flips": flips,
        "presents": presents,
        "durations": durations,
        "overlaps": overlaps,
        "active_spans": active_spans,
        "per_thread": per_thread,
        "lr_costs": lr_costs,
        "lr_counts": lr_counts,
    }


def parse_stderr(stderr_path: Path):
    data = {
        "perf": [], "gprof": [], "gpu": [], "shader": [], "mem": [], "dma": [],
        "dxbc_last": "", "pso_last": "", "edge_last": "",
        "vtx_stats": [], "budget": [], "blocks": [], "spu_interp": [], "spurs_ef": [],
        "banners": [],
    }
    if not stderr_path.exists():
        return data
    re_perf = re.compile(
        r'^\[PERF\]\s+([\d.]+)\s+fps(?:\s+\(([\d.]+)\s+ms/f\))?.*?tex\s+([\d.]+)s\s+\((\d+)%,\s*(\d+)\s+calls\).*?'
        r'vtx\s+([\d.]+)s\s+\((\d+)%,\s*([\d.]+)k\s+verts\).*?'
        r'sc\s+hit=(\d+)\s+miss=(\d+)\s+prom=(\d+)\s+\(vb=([\d.]+)MB\).*?'
        r'gf=(\d+)\s+\(([\d.]+)MB,\s*fb=(\d+)\).*?'
        r'render_frame\s+([\d.]+)s\s+\((\d+)%\).*?'
        r'prepass\s+([\d.]+)s\s+\((\d+)%\)\s+\[srv\s+([\d.]+)s\s+(\d+)%\s*\|\s*pso\s+([\d.]+)s\s+(\d+)%\s+(\d+)\s+calls\s+(\d+)\s+MISS\s+(\d+)KB\s+hashed\]'
    )
    re_gprof = re.compile(
        r'^\[GPROF\]\s+drain\s+([\d.]+)s\s+\((\d+)\s+calls,\s+cb\s+([\d.]+)s\s+\[(\d+)cp/(\d+)fp\],\s+key\s+([\d.]+)s\).*?'
        r'wait\s+([\d.]+)s\s*\|\s*vb=(\d+)\s+flips=(\d+)\s+\(fw=(\d+)\s+nd=(\d+)\).*?'
        r'spu\s+([\d.]+)s\s+\((\d+)\s+runs,\s+iw=(\d+)\).*?'
        r'llar\s+(\d+)k\s+\(cont\s+(\d+)k,\s+slp\s+(\d+),\s+([\d.]+)s\).*?'
        r'cpu\s+proc=([\d.]+)s\s+\(([\d.]+)\s+cores\)\s+rsx=([\d.]+)s'
    )
    re_gpu = re.compile(
        r'^\[D3D12-GPU\]\s+exec\s+([\d.]+)s\s+\(avg\s+([\d.]+)ms,\s+max\s+([\d.]+)ms,\s+n=(\d+),\s+passes=(\d+)\).*?'
        r'fence_wait\s+([\d.]+)s\s*\|\s*main_rb\s+([\d.]+)s\s+\((\d+)\s+calls\)'
    )
    re_shader = re.compile(
        r'^\[D3D12-SHADER\]\s+vp_dec\s+([\d.]+)ms\s+\((\d+)\)\s*\|\s*fp_dec\s+([\d.]+)ms\s+\((\d+)\)\s*\|\s*'
        r'dxbc\s+([\d.]+)ms\s+\((\d+)\)\s*\|\s*pso_create\s+([\d.]+)ms\s+\((\d+)\)\s*\|\s*caches\s+vs=(\d+)/(\d+)\s+fp=(\d+)/(\d+)'
    )
    re_mem = re.compile(
        r'^\[D3D12-MEM\]\s+offrt=(\d+)\s+\(([\d.]+)MB\)\s+cube=(\d+)\s+mip=(\d+)\s+ds=(\d+)\s*\|\s*'
        r'tex=(\d+)/(\d+)\s*\|\s*static_vb=([\d.]+)MB\s+ib=([\d.]+)MB\s*\|\s*tex_ring=([\d.]+)MB\s*\|\s*defer=(\d+)'
    )
    re_dma = re.compile(
        r'^\[SPU-DMA\]\s+gets=(\d+)\s+\(([\d.]+)MB\)\s*\|\s*puts=(\d+)\s+\(([\d.]+)MB\)\s*\|\s*lists=(\d+)'
    )
    paired_windows = []
    pending_perf = None
    pending_gprof = None
    with stderr_path.open("r", errors="replace") as f:
        for raw in f:
            line = raw.strip()
            if line.startswith("[PERF]"):
                m = re_perf.search(line)
                if m:
                    fps = float(m.group(1))
                    msf = float(m.group(2)) if m.group(2) else (1000.0 / fps if fps > 0 else 0.0)
                    rec = {
                        "fps": fps, "msf": msf,
                        "tex_s": float(m.group(3)), "tex_pct": int(m.group(4)), "tex_calls": int(m.group(5)),
                        "vtx_s": float(m.group(6)), "vtx_pct": int(m.group(7)), "kverts": float(m.group(8)),
                        "sc_hit": int(m.group(9)), "sc_miss": int(m.group(10)), "sc_prom": int(m.group(11)), "sc_mb": float(m.group(12)),
                        "gf": int(m.group(13)), "gf_mb": float(m.group(14)), "gf_fb": int(m.group(15)),
                        "rf_s": float(m.group(16)), "rf_pct": int(m.group(17)),
                        "pre_s": float(m.group(18)), "pre_pct": int(m.group(19)),
                        "srv_s": float(m.group(20)), "srv_pct": int(m.group(21)),
                        "pso_s": float(m.group(22)), "pso_pct": int(m.group(23)),
                        "pso_calls": int(m.group(24)), "pso_miss": int(m.group(25)), "pso_hash_kb": int(m.group(26)),
                    }
                    data["perf"].append(rec)
                    pending_perf = rec
                    pending_gprof = None
            elif line.startswith("[GPROF]"):
                m = re_gprof.search(line)
                if m:
                    rec = {
                        "drain_s": float(m.group(1)), "drain_calls": int(m.group(2)),
                        "cb_s": float(m.group(3)), "cb_cp": int(m.group(4)), "cb_fp": int(m.group(5)),
                        "key_s": float(m.group(6)), "wait_s": float(m.group(7)),
                        "vb": int(m.group(8)), "flips": int(m.group(9)),
                        "fw": int(m.group(10)), "nd": int(m.group(11)),
                        "spu_s": float(m.group(12)), "spu_runs": int(m.group(13)), "spu_iw": int(m.group(14)),
                        "llar_k": int(m.group(15)), "llar_cont_k": int(m.group(16)),
                        "llar_slp": int(m.group(17)), "llar_wait_s": float(m.group(18)),
                        "proc_cpu": float(m.group(19)), "cores": float(m.group(20)), "rsx_cpu": float(m.group(21)),
                    }
                    data["gprof"].append(rec)
                    pending_gprof = rec
            elif line.startswith("[D3D12-GPU]"):
                m = re_gpu.search(line)
                if m:
                    rec = {
                        "exec_s": float(m.group(1)), "avg_ms": float(m.group(2)), "max_ms": float(m.group(3)),
                        "n": int(m.group(4)), "passes": int(m.group(5)),
                        "fence_wait_s": float(m.group(6)), "main_rb_s": float(m.group(7)), "main_rb_n": int(m.group(8)),
                    }
                    data["gpu"].append(rec)
                    if pending_perf is not None:
                        paired_windows.append({"perf": pending_perf, "gprof": pending_gprof, "gpu": rec, "dma": None})
            elif line.startswith("[D3D12-SHADER]"):
                m = re_shader.search(line)
                if m:
                    data["shader"].append({
                        "vp_dec_ms": float(m.group(1)), "vp_dec_n": int(m.group(2)),
                        "fp_dec_ms": float(m.group(3)), "fp_dec_n": int(m.group(4)),
                        "dxbc_ms": float(m.group(5)), "dxbc_n": int(m.group(6)),
                        "pso_create_ms": float(m.group(7)), "pso_create_n": int(m.group(8)),
                        "vs_used": int(m.group(9)), "vs_cap": int(m.group(10)),
                        "fp_used": int(m.group(11)), "fp_cap": int(m.group(12)),
                    })
            elif line.startswith("[D3D12-MEM]"):
                m = re_mem.search(line)
                if m:
                    data["mem"].append({
                        "offrt": int(m.group(1)), "offrt_mb": float(m.group(2)),
                        "cube": int(m.group(3)), "mip": int(m.group(4)), "ds": int(m.group(5)),
                        "tex": int(m.group(6)), "tex_cap": int(m.group(7)),
                        "static_vb_mb": float(m.group(8)), "static_ib_mb": float(m.group(9)),
                        "tex_ring_mb": float(m.group(10)), "defer": int(m.group(11)),
                    })
            elif line.startswith("[SPU-DMA]"):
                m = re_dma.search(line)
                if m:
                    rec = {
                        "gets": int(m.group(1)), "get_mb": float(m.group(2)),
                        "puts": int(m.group(3)), "put_mb": float(m.group(4)),
                        "lists": int(m.group(5)),
                    }
                    data["dma"].append(rec)
                    if paired_windows and paired_windows[-1]["dma"] is None:
                        paired_windows[-1]["dma"] = rec
            elif line.startswith("[D3D12-DXBC]"):
                data["dxbc_last"] = line
            elif line.startswith("[D3D12-PSO]"):
                data["pso_last"] = line
            elif line.startswith("[edge-hle]"):
                data["edge_last"] = line
            elif line.startswith("[vtx-stats]"):
                data["vtx_stats"].append(line)
            elif line.startswith("[BUDGET]"):
                data["budget"].append(line)
            elif line.startswith("[BLOCK]"):
                data["blocks"].append(line)
            elif "spu-interp" in line.lower() or line.startswith("[interp"):
                data["spu_interp"].append(line)
            elif "[spurs-ef]" in line.lower() or "ef-stats" in line.lower() or "eventflag" in line.lower():
                data["spurs_ef"].append(line)
            elif line.startswith(("[flip pacing]", "[samp]", "[D3D12-GPU] timestamp")):
                data["banners"].append(line)
    data["paired"] = paired_windows
    return data


def parse_host_csv(host_csv: Path):
    rows = []
    if not host_csv.exists():
        return rows
    with host_csv.open("r", errors="replace") as f:
        for r in csv.DictReader(f):
            rows.append(r)
    return rows


def to_floats(rows, key, scale=1.0):
    vals = []
    for r in rows:
        v = r.get(key)
        if v not in (None, ""):
            try:
                vals.append(float(v) * scale)
            except ValueError:
                pass
    return vals


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("capture", type=Path)
    ap.add_argument("--exe", type=Path, default=Path("build/MLB16Recomp.exe"))
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    cap = args.capture.resolve()
    root = Path(__file__).resolve().parents[1]
    exe = args.exe.resolve()

    tl = parse_timeline(cap / "timeline.txt")
    sd = parse_stderr(cap / "stderr.log")
    host = parse_host_csv(cap / "host.csv")
    nid_map = load_nid_map(root)
    func_table = load_ppu_func_table(root)

    lines = []
    add = lines.append
    add(f"# Deep Profiling Report: `{cap.name}`")
    add("")
    if sd["banners"]:
        add("Runtime markers:")
        for b in sd["banners"][:6]:
            add(f"- `{b}`")
        add("")

    # 1. Frame-level
    add("## 1. Frame-Level Timing")
    if tl and len(tl["durations"]) >= 1:
        durs = tl["durations"]
        fps = 1000.0 / mean(durs)
        add(f"- **Timeline header**: `{tl['header']}`")
        add(f"- **Guest flip requests**: **{fps:.2f} FPS** over {len(durs)} intervals — {fmt_stats(durs)}")
        over = [sum(1 for d in durs if d > lim) for lim in (8.33, 16.67, 33.33, 50.0)]
        add(f"- **Frame spikes**: >8.33ms={over[0]}, >16.67ms={over[1]}, >33.33ms={over[2]}, >50ms={over[3]}")
        add("")
        add("### Per-Frame Span Breakdown (overlapping across threads)")
        add("| Span | Mean (ms) | Median (ms) | P95 (ms) | Max (ms) |")
        add("| --- | ---: | ---: | ---: | ---: |")
        for name in SPAN_NAMES.values():
            if name not in tl["active_spans"]:
                continue
            vals = [row[name] for row in tl["overlaps"]]
            add(f"| {name} | {mean(vals):.2f} | {median(vals):.2f} | {pct(vals, 95):.2f} | {max(vals):.2f} |")
        add("")
        slowest = sorted(range(len(durs)), key=durs.__getitem__, reverse=True)[:10]
        add("### Top 10 Slowest Flip Intervals")
        add("| Time (s) | Flip (ms) | Key Stages |")
        add("| ---: | ---: | --- |")
        for i in slowest:
            row = tl["overlaps"][i]
            det = ", ".join(
                f"{k} {row[k]:.1f}ms"
                for k in ("RSX FIFO drain", "GPU encode", "GPU wait", "GPU readback", "GPU exec")
                if k in tl["active_spans"]
            )
            add(f"| {tl['flips'][i]/1e6:.3f} | {durs[i]:.2f} | {det} |")
        add("")

    if sd["perf"]:
        fps_v = [x["fps"] for x in sd["perf"]]
        ms_v = [x["msf"] for x in sd["perf"]]
        add(f"- **`[PERF]` windows ({len(sd['perf'])} × 20 frames)**: FPS {fmt_stats(fps_v, 'fps')}; frame time {fmt_stats(ms_v, 'ms')}")
        add("")
    heavy = [w for w in sd.get("paired", []) if w["perf"]["gf"] >= 5000]
    if heavy:
        add(f"### Heavy Gameplay Windows (`gf >= 5000 / 20f`, {len(heavy)} windows = {len(heavy)*20} frames)")
        hp = [w["perf"] for w in heavy]
        hg = [w["gprof"] for w in heavy if w["gprof"]]
        hgpu = [w["gpu"] for w in heavy if w["gpu"]]
        hdma = [w["dma"] for w in heavy if w["dma"]]
        sh = sum(x["sc_hit"] for x in hp)
        sm = sum(x["sc_miss"] for x in hp)
        add(f"- **FPS / frame time**: mean **{mean(x['fps'] for x in hp):.2f} fps** / med {median(x['fps'] for x in hp):.2f} fps ({mean(x['msf'] for x in hp):.2f} ms/f avg, {median(x['msf'] for x in hp):.2f} ms/f med)")
        add(f"- **`render_frame`**: **{mean(x['rf_s']*1000/20 for x in hp):.2f} ms/f** (`prepass` {mean(x['pre_s']*1000/20 for x in hp):.2f}, `srv` {mean(x['srv_s']*1000/20 for x in hp):.2f}, `pso` {mean(x['pso_s']*1000/20 for x in hp):.2f})")
        add(f"- **`tex` / `vtx`**: `tex` {mean(x['tex_s']*1000/20 for x in hp):.2f} ms/f ({mean(x['tex_calls']/20 for x in hp):.0f} calls/f) | `vtx` {mean(x['vtx_s']*1000/20 for x in hp):.2f} ms/f ({mean(x['kverts']/20 for x in hp):.0f}k verts/f)")
        add(f"- **GPU-fetch & Static cache**: {mean(x['gf']/20 for x in hp):.0f} draws/f ({mean(x['gf_mb']/20 for x in hp):.2f} MB/f, fb={sum(x['gf_fb'] for x in hp)}) | static cache hit={sh} miss={sm} (**{100.0*sh/max(1,sh+sm):.1f}%**)")
        add(f"- **PSO lookups**: {mean(x['pso_calls']/20 for x in hp):.0f} calls/f, total misses={sum(x['pso_miss'] for x in hp)}")
        if hg:
            add(f"- **FIFO drain**: **{mean(x['drain_s']*1000/20 for x in hg):.2f} ms/f** (`cb` {mean(x['cb_s']*1000/20 for x in hg):.2f}, `key` {mean(x['key_s']*1000/20 for x in hg):.2f}, {mean(x['drain_calls']/20 for x in hg):.1f} calls/f)")
            add(f"- **RSX walker thread CPU**: **{mean(x['rsx_cpu']*1000/20 for x in hg):.2f} ms/f** | process CPU: {mean(x['cores'] for x in hg):.2f} cores")
            add(f"- **SPU busy (summed across threads)**: {mean(x['spu_s']*1000/20 for x in hg):.2f} ms/f ({mean(x['spu_runs']/20 for x in hg):.1f} runs/f)")
            add(f"- **LLAR lock-line**: {mean(x['llar_k']/20 for x in hg):.1f}k/f, cont={mean(x['llar_cont_k']/20 for x in hg):.2f}k/f, wait={mean(x['llar_wait_s']*1000/20 for x in hg):.3f} ms/f")
        if hgpu:
            add(f"- **GPU exec**: **{mean(x['avg_ms'] for x in hgpu):.2f} ms/f** avg, {max(x['max_ms'] for x in hgpu):.2f} ms max, {mean(x['passes']/20 for x in hgpu):.1f} passes/f | `fence_wait` {mean(x['fence_wait_s']*1000/20 for x in hgpu):.3f} ms/f | `main_rb` {mean(x['main_rb_s']*1000/20 for x in hgpu):.3f} ms/f ({mean(x['main_rb_n']/20 for x in hgpu):.2f} calls/f)")
        if hdma:
            add(f"- **SPU DMA**: GET {mean(x['gets']/20 for x in hdma):.0f}/f ({mean(x['get_mb']/20 for x in hdma):.2f} MB/f) | PUT {mean(x['puts']/20 for x in hdma):.0f}/f ({mean(x['put_mb']/20 for x in hdma):.2f} MB/f) | lists {mean(x['lists']/20 for x in hdma):.1f}/f")
        add("")

    # 2. Thread-level
    add("## 2. Thread-Level Breakdown")
    if tl and tl["per_thread"]:
        add("| TID | Thread Name | PPU Syscall (ms) | PPU Usleep (ms) | PPU HLE (ms) | Drain/GPU (ms) |")
        add("| ---: | --- | ---: | ---: | ---: | ---: |")
        rows_t = []
        for tid, d in tl["per_thread"].items():
            tot = sum(d.values())
            rows_t.append((tot, tid, d))
        for _, tid, d in sorted(rows_t, reverse=True)[:20]:
            nm = tl["tnames"].get(tid, f"tid_{tid}")
            dg = d["RSX FIFO drain"] + d["GPU encode"] + d["GPU wait"] + d["GPU readback"] + d["GPU exec"]
            add(f"| {tid} | {nm} | {d['PPU syscall']:.1f} | {d['PPU usleep']:.1f} | {d['PPU HLE']:.1f} | {dg:.1f} |")
        add("")
    if sd["gprof"]:
        cores = [x["cores"] for x in sd["gprof"]]
        rsx_pct = [100.0 * x["rsx_cpu"] / max(0.001, x["drain_s"] + x["wait_s"]) for x in sd["gprof"]]
        add(f"- **Process CPU utilization**: {fmt_stats(cores, 'cores')}")
        add(f"- **RSX walker thread CPU / window**: {fmt_stats([x['rsx_cpu']*1000.0 for x in sd['gprof']], 'ms')}")
        add("")
    if sd["blocks"]:
        add(f"- **`[BLOCK]` samples captured**: {len(sd['blocks'])} (last 10):")
        for b in sd["blocks"][-10:]:
            add(f"  - `{b}`")
        add("")

    # 3. CPU Functions & Basic Blocks (from PS3_SAMPLE_RVAS)
    add("## 3. CPU Functions & Basic Blocks")
    rva_path = cap / "rvas.txt"
    if rva_path.exists():
        counts = Counter()
        total = 0
        ext = 0
        with rva_path.open("r", errors="ignore") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                try:
                    r = int(s, 16)
                except ValueError:
                    continue
                total += 1
                if r == 0:
                    ext += 1
                else:
                    counts[r] += 1
        in_exe = total - ext
        add(f"- **RVA samples (`rvas.txt`)**: {total} total ({in_exe} in `MLB16Recomp.exe` = {100.0*in_exe/max(1,total):.1f}%, {ext} external OS/driver/idle = {100.0*ext/max(1,total):.1f}%)")
        top_rvas = [r for r, _ in counts.most_common(120)]
        sym_map = symbolize_rvas(top_rvas, exe)
        by_sub = Counter()
        by_func = Counter()
        by_bb = []
        for rva, cnt in counts.most_common(120):
            fn, src, off = sym_map.get(rva, (f"rva_0x{rva:x}", "", 0))
            sub = classify_symbol(fn, src)
            by_sub[sub] += cnt
            by_func[(fn, sub)] += cnt
            bb_label = f"{fn}+0x{off:X}" if off else fn
            if src and src not in ("??:0", "??:?"):
                if re.search(r':\d+$', src):
                    sfile, sline = src.rsplit(":", 1)
                    bb_label = f"{fn} ({Path(sfile).name}:{sline})"
                else:
                    bb_label = f"{bb_label} [{src}]"
            by_bb.append((rva, cnt, bb_label, sub))
        by_sub["Host OS / Driver / Idle"] += ext
        add("")
        add("### Subsystem CPU Share (top 120 RVAs + external)")
        add("| Subsystem | Samples | Share (%) |")
        add("| --- | ---: | ---: |")
        for sub, cnt in by_sub.most_common():
            add(f"| {sub} | {cnt} | {100.0*cnt/max(1,total):.1f}% |")
        add("")
        add("### Top 25 Hot Functions")
        add("| Function | Subsystem | Samples | Share of exe (%) |")
        add("| --- | --- | ---: | ---: |")
        for (fn, sub), cnt in by_func.most_common(25):
            add(f"| `{fn}` | {sub} | {cnt} | {100.0*cnt/max(1,in_exe):.2f}% |")
        add("")
        add("### Top 25 Hot Basic Blocks / Source Locations (RVAs)")
        add("| RVA | Location | Samples | Share of exe (%) |")
        add("| --- | --- | ---: | ---: |")
        for rva, cnt, lbl, _ in by_bb[:25]:
            add(f"| `0x{rva:x}` | `{lbl}` | {cnt} | {100.0*cnt/max(1,in_exe):.2f}% |")
        add("")
    else:
        add("- `rvas.txt` not present in this capture (run `tools/profile.ps1 -Deep -UnlockFps` to capture 2 ms RVA samples).")
        add("")

    # Guest PPU LR sites from ftrace
    if tl and tl["lr_costs"]:
        top_lr = sorted(tl["lr_costs"].items(), key=lambda kv: -kv[1])[:15]
        target_lrs = {site for (_, _, _, site), _ in top_lr}
        bb_map = find_basic_blocks_for_lrs(target_lrs, root)
        loc_cache = {}
        add("### Top 15 Guest PPU Wait/Call Sites (ftrace LR → function / basic block)")
        add("| Kind | Thread | ID / NID | LR | Function / Basic Block | Calls | Total (ms) | Avg (ms) |")
        add("| --- | --- | --- | --- | --- | ---: | ---: | ---: |")
        for (kind_s, thr, arg, site), ms in top_lr:
            tnm = tl["tnames"].get(thr, f"tid_{thr}")
            id_str = f"0x{arg:X}"
            if kind_s == "PPU HLE" and arg in nid_map:
                id_str = f"`{nid_map[arg]}` (`0x{arg:X}`)"
            if site in bb_map:
                fn, loc, fname = bb_map[site]
                bb_str = f"`{fn}` / `{loc}` (`{fname}`)"
            else:
                bb_str = f"`{resolve_guest_lr(site, func_table, loc_cache, root)}`"
            cnt = tl["lr_counts"][(kind_s, thr, arg, site)]
            add(f"| {kind_s} | {thr} ({tnm}) | {id_str} | `0x{site:X}` | {bb_str} | {cnt} | {ms:.1f} | {ms/max(1,cnt):.2f} |")
        add("")

    # 4. GPU & Draw Pipeline
    add("## 4. GPU & Draw Pipeline")
    if sd["gpu"]:
        add(f"- **GPU exec avg/window**: {fmt_stats([x['avg_ms'] for x in sd['gpu']], 'ms')}")
        add(f"- **GPU exec max/window**: {fmt_stats([x['max_ms'] for x in sd['gpu']], 'ms')}")
        add(f"- **Passes / 20 frames**: {fmt_stats([float(x['passes']) for x in sd['gpu']], 'passes')}")
        add(f"- **Fence wait / 20 frames**: {fmt_stats([x['fence_wait_s']*1000.0 for x in sd['gpu']], 'ms')}")
        add(f"- **Main-RAM RT readback (`main_rb`)**: {fmt_stats([x['main_rb_s']*1000.0 for x in sd['gpu']], 'ms')}, calls/window {fmt_stats([float(x['main_rb_n']) for x in sd['gpu']], '')}")
    if host:
        g3d = to_floats(host, "gpu_3d_max_pct")
        gcp = to_floats(host, "gpu_copy_max_pct")
        add(f"- **Windows GPU 3D util**: {fmt_stats(g3d, '%')}")
        add(f"- **Windows GPU Copy util**: {fmt_stats(gcp, '%')}")
    if sd["perf"]:
        add(f"- **`render_frame` / 20 frames**: {fmt_stats([x['rf_s']*1000.0 for x in sd['perf']], 'ms')} ({fmt_stats([float(x['rf_pct']) for x in sd['perf']], '%')})")
        add(f"- **`prepass` / 20 frames**: {fmt_stats([x['pre_s']*1000.0 for x in sd['perf']], 'ms')}")
        add(f"- **`srv` / 20 frames**: {fmt_stats([x['srv_s']*1000.0 for x in sd['perf']], 'ms')}")
        add(f"- **`tex` / 20 frames**: {fmt_stats([x['tex_s']*1000.0 for x in sd['perf']], 'ms')}, calls/window {fmt_stats([float(x['tex_calls']) for x in sd['perf']], '')}")
        add(f"- **`vtx` / 20 frames**: {fmt_stats([x['vtx_s']*1000.0 for x in sd['perf']], 'ms')}, kverts/window {fmt_stats([x['kverts'] for x in sd['perf']], 'k')}")
        add(f"- **Static geom cache**: hit={sum(x['sc_hit'] for x in sd['perf'])}, miss={sum(x['sc_miss'] for x in sd['perf'])}, prom={sum(x['sc_prom'] for x in sd['perf'])}, peak VB={max(x['sc_mb'] for x in sd['perf']):.1f} MB")
        add(f"- **GPU-fetch draws/window**: {fmt_stats([float(x['gf']) for x in sd['perf']], '')}, MB/window {fmt_stats([x['gf_mb'] for x in sd['perf']], 'MB')}, total fallbacks={sum(x['gf_fb'] for x in sd['perf'])}")
    if sd["vtx_stats"]:
        add("- **Vertex stats (last 4 windows)**:")
        for v in sd["vtx_stats"][-4:]:
            add(f"  - `{v}`")
    if sd["budget"]:
        add(f"- **Frame budget warnings**: {len(sd['budget'])} (sample: `{sd['budget'][-1]}`)")
    add("")

    # 5. Shaders & Translation
    add("## 5. Shaders & Shader Translation")
    if sd["shader"]:
        last = sd["shader"][-1]
        add(f"- **VP decompile total**: {sum(x['vp_dec_ms'] for x in sd['shader']):.2f} ms across {sum(x['vp_dec_n'] for x in sd['shader'])} calls")
        add(f"- **FP decompile total**: {sum(x['fp_dec_ms'] for x in sd['shader']):.2f} ms across {sum(x['fp_dec_n'] for x in sd['shader'])} calls")
        add(f"- **DXBC compile/load total**: {sum(x['dxbc_ms'] for x in sd['shader']):.2f} ms across {sum(x['dxbc_n'] for x in sd['shader'])} calls")
        add(f"- **PSO create total**: {sum(x['pso_create_ms'] for x in sd['shader']):.2f} ms across {sum(x['pso_create_n'] for x in sd['shader'])} calls")
        add(f"- **Shader caches at end**: VS={last['vs_used']}/{last['vs_cap']}, FP={last['fp_used']}/{last['fp_cap']}")
    if sd["perf"]:
        add(f"- **`[PERF]` PSO lookup/window**: {fmt_stats([x['pso_s']*1000.0 for x in sd['perf']], 'ms')}, calls/window {fmt_stats([float(x['pso_calls']) for x in sd['perf']], '')}, total MISS={sum(x['pso_miss'] for x in sd['perf'])}, total hashed={sum(x['pso_hash_kb'] for x in sd['perf'])} KB")
    if sd["dxbc_last"]:
        add(f"- **`[D3D12-DXBC]`**: `{sd['dxbc_last']}`")
    if sd["pso_last"]:
        add(f"- **`[D3D12-PSO]`**: `{sd['pso_last']}`")
    add("")

    # 6. GPU Memory & Host RAM
    add("## 6. GPU Memory (VRAM) & Host RAM / I/O")
    if host:
        vded = to_floats(host, "vram_ded_mb")
        vshr = to_floats(host, "vram_shr_mb")
        ws = to_floats(host, "working_set_bytes", 1.0 / (1024 * 1024))
        ior = to_floats(host, "io_read_bytes_per_s", 1.0 / (1024 * 1024))
        add(f"- **Dedicated VRAM**: {fmt_stats(vded, 'MB')}")
        add(f"- **Shared VRAM**: {fmt_stats(vshr, 'MB')}")
        add(f"- **Host Working Set RAM**: {fmt_stats(ws, 'MB')}")
        add(f"- **Disk I/O Read**: {fmt_stats(ior, 'MB/s')}")
    if sd["mem"]:
        last = sd["mem"][-1]
        add(f"- **D3D12 Pools (peak / last)**: OffRT={max(x['offrt'] for x in sd['mem'])} ({max(x['offrt_mb'] for x in sd['mem']):.1f} MB), Cube={max(x['cube'] for x in sd['mem'])}, Mip={max(x['mip'] for x in sd['mem'])}, DS={max(x['ds'] for x in sd['mem'])}, Tex={max(x['tex'] for x in sd['mem'])}/{last['tex_cap']}, StaticVB={max(x['static_vb_mb'] for x in sd['mem']):.1f} MB, StaticIB={max(x['static_ib_mb'] for x in sd['mem']):.1f} MB, TexRing={max(x['tex_ring_mb'] for x in sd['mem']):.1f} MB, Defer={max(x['defer'] for x in sd['mem'])}")
    add("")

    # 7. DMA & CPU<->GPU<->RAM Sync
    add("## 7. DMA & CPU↔GPU↔RAM Synchronization")
    if sd["dma"]:
        add(f"- **SPU DMA GETs**: total {sum(x['gets'] for x in sd['dma'])} ({sum(x['get_mb'] for x in sd['dma']):.1f} MB); per window {fmt_stats([x['get_mb'] for x in sd['dma']], 'MB')}")
        add(f"- **SPU DMA PUTs**: total {sum(x['puts'] for x in sd['dma'])} ({sum(x['put_mb'] for x in sd['dma']):.1f} MB); per window {fmt_stats([x['put_mb'] for x in sd['dma']], 'MB')}")
        add(f"- **SPU DMA Lists**: total {sum(x['lists'] for x in sd['dma'])}")
    if sd["gprof"]:
        add(f"- **GCM FIFO drain / 20 frames**: {fmt_stats([x['drain_s']*1000.0 for x in sd['gprof']], 'ms')}, cb {fmt_stats([x['cb_s']*1000.0 for x in sd['gprof']], 'ms')}, key {fmt_stats([x['key_s']*1000.0 for x in sd['gprof']], 'ms')}")
        add(f"- **GCM walker idle wait / 20 frames**: {fmt_stats([x['wait_s']*1000.0 for x in sd['gprof']], 'ms')}")
        add(f"- **Flip pacing not-due (`nd`)**: sum={sum(x['nd'] for x in sd['gprof'])}, avg/window={mean(x['nd'] for x in sd['gprof']):.1f}")
        add(f"- **SPU busy / 20 frames**: {fmt_stats([x['spu_s']*1000.0 for x in sd['gprof']], 'ms')}, runs/window {fmt_stats([float(x['spu_runs']) for x in sd['gprof']], '')}, idle_wakes={sum(x['spu_iw'] for x in sd['gprof'])}")
        add(f"- **LLAR lock-line**: total={sum(x['llar_k'] for x in sd['gprof'])}k, cont={sum(x['llar_cont_k'] for x in sd['gprof'])}k, sleeps={sum(x['llar_slp'] for x in sd['gprof'])}, wait={sum(x['llar_wait_s'] for x in sd['gprof'])*1000.0:.2f} ms")
    if sd["edge_last"]:
        add(f"- **`[edge-hle]`**: `{sd['edge_last']}`")
    if sd["spu_interp"]:
        add(f"- **SPU Interpreter stats**: `{sd['spu_interp'][-1]}`")
    if sd["spurs_ef"]:
        add(f"- **SPURS EventFlag stats**: `{sd['spurs_ef'][-1]}`")
    add("")

    report = "\n".join(lines) + "\n"
    if args.out:
        args.out.write_text(report, encoding="utf-8")
        print(f"Wrote deep profile report to {args.out}")
    print(report)


if __name__ == "__main__":
    main()
