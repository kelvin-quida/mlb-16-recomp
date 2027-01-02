"""Generate the SPU registrations for the MLB 16 01.00 disc executable."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile


WWS_ADDRESS = 0x01057600
WWS_SIZE = 12032
WWS_ENTRY = 0x0A00
WWS_FINGERPRINT = 0x75BFE68AE96D7577
EDGE_MODULE_ADDRESS = 0x01151100
EDGE_MODULE_SIZE = 67648
EDGE_MODULE_SHA256 = "0ddc0ba379a28dadea8e8ff52a0723e696e62df3a4614a50f1dbaaba2fa0a4c2"
EDGE_MODULE = "jobmod_8985f4aa5d54_eF5B8"
EDGE_EXTRA_ENTRIES = (0x0A8A0, 0x108EC)

# The relocatable WWS job has a zero link base, so the fixed-address
# job scanner omits it. MLB loads it at 0x4000. Shuffle tables start at 0x67e0.
START_JOB_SHA256 = "7b347f7c06cb2215c3e972e0248fc0794a8f993ccd64d97815f82b943c910c73"


def lift_start_job(jobs: Path, elf):
    import lift_jobmods
    from ppu_loader import read_vaddr

    raw = read_vaddr(elf, 0x0109D180, 0x2C10)
    if not raw or hashlib.sha256(raw).hexdigest() != START_JOB_SHA256:
        raise ValueError("Unexpected MLB 16 startup job")
    name = "jobmod_start"
    with tempfile.TemporaryDirectory(prefix="mlb16-start-") as directory:
        job = lift_jobmods.lift_module(raw, name, str(jobs), str(Path(directory) / "start.elf"),
                                       True, base=0x4000, code_end=0x67E0)
    if not job or job["unsupported"] or job["entry"] != 0x4030:
        raise ValueError("Failed to lift the startup job")
    manifest = json.loads((jobs / "jobmods_manifest.json").read_text())
    image = lift_jobmods.JOBMOD_IMAGE_BASE + len(manifest)
    sig = ", ".join(f"0x{x:02x}" for x in raw[:16])
    with (jobs / name / "spu_recomp.c").open("a", encoding="utf-8") as f:
        f.write(f"""
extern void spu_begin_image(int);
extern void spu_overlay_register_sig(const uint8_t sig[16], int image_id);
__attribute__((constructor)) static void mlb16_register_start_job(void)
{{
    spu_begin_image({image});
    jobmod_start_spu_recomp_register();
    spu_begin_image(0);
    spu_overlay_register_sig((const uint8_t[16]){{{sig}}}, {image});
}}
""")


def lift_edge_entries(jobs: Path, module: bytes):
    import lift_jobmods

    manifest_path = jobs / "jobmods_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    job = next(job for job in manifest if job["name"] == EDGE_MODULE)
    # These indirect entry points belong to this hash-verified module only.
    # Keep its verified code region and image registration from the SDK pass.
    with tempfile.TemporaryDirectory(prefix="mlb16-edge-") as directory:
        output = Path(directory)
        original_entries = lift_jobmods.EXTRA_FUNCS
        extra_entries = [hex(pc) for pc in EDGE_EXTRA_ENTRIES]
        lift_jobmods.EXTRA_FUNCS = original_entries + extra_entries
        try:
            lifted = lift_jobmods.lift_module(
                module, EDGE_MODULE, output, str(output / "edge.elf"), True,
                code_end=job["code_end"], base=job["base"],
            )
        finally:
            lift_jobmods.EXTRA_FUNCS = original_entries
        if not lifted or lifted["unsupported"]:
            raise ValueError("Could not lift the extra Edge geometry entries")

        source = (output / EDGE_MODULE / "spu_recomp.c").read_text(encoding="utf-8")
        for pc in EDGE_EXTRA_ENTRIES:
            registration = f"{{ 0x{pc:08X}u, {EDGE_MODULE}_spu_func_{pc:08X},"
            if registration not in source:
                raise ValueError(f"Edge geometry entry {pc:#x} did not register")
        for name in ("spu_recomp.c", "spu_recomp.h"):
            (jobs / EDGE_MODULE / name).write_bytes((output / EDGE_MODULE / name).read_bytes())

    job["funcs"] = lifted["funcs"]
    job["unsupported"] = lifted["unsupported"]
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def install_edge_hook(jobs: Path):
    source = jobs / EDGE_MODULE / "spu_recomp.c"
    code = source.read_text(encoding="utf-8")
    entry = f"void {EDGE_MODULE}_spu_func_00010700(spu_context* ctx) {{\n"
    hook = (
        "#ifdef MLB16_EDGE_HLE\n"
        "        extern int edge_hle_runtime_try_vm(spu_context* ctx);\n"
        "        if (edge_hle_runtime_try_vm(ctx)) { SPU_RET(ctx); }\n"
        "#endif\n"
    )
    if code.count(entry) != 1:
        raise ValueError(f"Expected one Edge geometry entry in {source}")
    original = code
    if entry + hook not in code:
        code = code.replace(entry, entry + hook, 1)
    label = "loc_0000E92C:\n"
    include = '#ifdef MLB16_SPU_E92C\n#include "src/spu/edge_e92c.h"\n#endif\n'
    if include not in code:
        helpers = '#include "../../runtime/spu/spu_helpers.h"\n'
        if code.count(helpers) != 1 or code.count(label) != 2:
            raise ValueError(f"Unexpected Edge E92C layout in {source}")
        code = code.replace(helpers, helpers + include)
        # Back edges still target the original label, including interrupt polls.
        prefix = "#ifdef MLB16_SPU_E92C\n        if (!ctx->int_enable) mlb16_edge_fill_prefix(ctx);\n#endif\n"
        code = code.replace(label, prefix + label)
    helpers = '#include "../../runtime/spu/spu_helpers.h"\n'
    subpixel_helper = (
        "#include <stdlib.h>\n"
        "static inline int mlb16_edge_spu_subpixel_cull(void) {\n"
        "        static int enabled = -1;\n"
        "        if (enabled < 0) {\n"
        '                const char* e = getenv("EDGE_SUBPIXEL_CULL");\n'
        "                enabled = (e && e[0] == '1') ? 1 : 0;\n"
        "        }\n"
        "        return enabled;\n"
        "}\n"
    )
    if subpixel_helper not in code:
        old_nomsaa = "        ctx->gpr[28] = spu_and(ctx->gpr[84], ctx->gpr[27]);\n"
        new_nomsaa = (
            "        ctx->gpr[28] = mlb16_edge_spu_subpixel_cull() "
            "? spu_and(ctx->gpr[84], ctx->gpr[27]) : spu_fsmbi(0xFFFF);\n"
        )
        old_msaa4 = "        ctx->gpr[81] = spu_cgt(ctx->gpr[71], ctx->gpr[63]);\n"
        new_msaa4 = (
            "        ctx->gpr[81] = mlb16_edge_spu_subpixel_cull() "
            "? spu_cgt(ctx->gpr[71], ctx->gpr[63]) : spu_il(0);\n"
        )
        if code.count(helpers) != 1:
            raise ValueError(f"Expected one spu_helpers include in {source}")
        if code.count(old_nomsaa) != 2 or code.count(old_msaa4) != 2:
            raise ValueError(f"Unexpected Edge subpixel cull layout in {source}")
        code = code.replace(helpers, helpers + subpixel_helper, 1)
        code = code.replace(old_nomsaa, new_nomsaa)
        code = code.replace(old_msaa4, new_msaa4)
    if code != original:
        source.write_text(code, encoding="utf-8")


def write_job_signatures(jobs: Path, first_image_id: int, elf_path: Path):
    from lift_jobmods import find_engine_modules
    from spu_elf import validate_spu_elf

    manifest = json.loads((jobs / "jobmods_manifest.json").read_text())
    signatures = [bytes.fromhex(job["sig"]) for job in manifest]
    if any(len(signature) != 16 for signature in signatures) or len(set(signatures)) != len(signatures):
        raise ValueError("WWS job signatures must be distinct 16-byte headers")

    spu = jobs.parent
    inventory = json.loads((spu / "inventory.json").read_text())
    raw_jobs = dict(find_engine_modules(elf_path.read_bytes()))
    full_lifts = {}
    for image in inventory["programs"]:
        data = (spu / image["name"] / "image.elf").read_bytes()
        for segment in validate_spu_elf(data)["executable"]:
            start = segment["off"]
            sig = data[start:start + 16]
            for job, signature in zip(manifest, signatures):
                if (signature == sig and job["base"] == segment["addr"]
                        and job["size"] <= segment["filesz"]):
                    if raw_jobs[job["ea"]] == data[start:start + job["size"]]:
                        full_lifts[signature] = image["image_id"]

    lines = [
        "/* Match WWS jobs copied to guest heap or loaded through DMA lists. */",
        "#include <stdint.h>",
        "extern void spu_overlay_register_sig(const uint8_t sig[16], int image_id);",
        "__attribute__((constructor)) static void mlb16_register_job_signatures(void)",
        "{",
    ]
    for image_id, signature in enumerate(signatures, first_image_id):
        values = ", ".join(f"0x{byte:02x}" for byte in signature)
        owner = full_lifts.get(signature, image_id)
        lines.append(f"    spu_overlay_register_sig((const uint8_t[16]){{{values}}}, {owner});")
    lines.extend(["}", ""])
    (jobs / "jobmods_signatures.c").write_text("\n".join(lines), encoding="utf-8")


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, default=root / "ps3recomp")
    parser.add_argument("--elf", type=Path, default=root / "EBOOT.elf")
    args = parser.parse_args()

    sdk_tools = args.sdk.resolve() / "tools"
    sys.path.insert(0, str(sdk_tools))
    from build_spu_workloads import fnv1a64
    from elf_parser import ELFFile
    from lift_jobmods import JOBMOD_IMAGE_BASE
    from ppu_loader import read_vaddr
    from wrap_spu_elf import wrap

    elf_path = args.elf.resolve()
    elf = ELFFile(str(elf_path))
    elf.load()
    policy = read_vaddr(elf, WWS_ADDRESS, WWS_SIZE)
    if policy is None or fnv1a64(policy) != WWS_FINGERPRINT:
        parser.error("the ELF does not contain the expected MLB 16 01.00 WWS policy")
    # The MLB 15 bridge depends on the VM layout and its fixed LS callbacks.
    edge_module = read_vaddr(elf, EDGE_MODULE_ADDRESS, EDGE_MODULE_SIZE)
    if edge_module is None or hashlib.sha256(edge_module).hexdigest() != EDGE_MODULE_SHA256:
        parser.error("the ELF does not contain the verified Edge geometry module")

    policy_input = root / "generated" / "wws"
    policy_input.mkdir(parents=True, exist_ok=True)
    policy_elf = policy_input / "wws_policy.elf"
    policy_elf.write_bytes(wrap(policy, base=WWS_ENTRY, entry=WWS_ENTRY))

    spu = root / "spu"
    subprocess.run(
        [sys.executable, "-B", str(sdk_tools / "build_spu_workloads.py"),
         "--input", str(elf_path), "--lifted", str(spu),
         "--out", str(spu / "spu_workloads.c"), "--constructor", "--merge-chunks"],
        check=True,
    )
    # The WWS policy interleaves tables with code. Use the SDK's explicit-image
    # mode and supply the IRQ vector, as the instruction scan starts at 0xA00.
    subprocess.run(
        [sys.executable, "-B", str(sdk_tools / "build_spu_workloads.py"),
         "--images", str(policy_input), "--lifted", str(spu / "wws"),
         "--out", str(spu / "wws" / "register.c"), "--register-fn", "mlb16_wws_register",
         "--constructor", "--merge-chunks", "--extra-funcs", "wws_policy=0xA2C"],
        check=True,
    )
    subprocess.run(
        [sys.executable, "-B", str(sdk_tools / "lift_jobmods.py"),
         "--engine-elf", str(elf_path), "--out", str(spu / "jobs"),
         "--symbol-prefix", "mlb16", "--merge-chunks"],
        check=True,
    )
    write_job_signatures(spu / "jobs", JOBMOD_IMAGE_BASE, elf_path)
    lift_edge_entries(spu / "jobs", edge_module)
    install_edge_hook(spu / "jobs")
    lift_start_job(spu / "jobs", elf)


if __name__ == "__main__":
    main()
