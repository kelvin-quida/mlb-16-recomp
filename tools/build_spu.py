"""Generate the SPU registrations for the MLB 16 01.00 disc executable."""

import argparse
import json
from pathlib import Path
import subprocess
import sys


WWS_ADDRESS = 0x01057600
WWS_SIZE = 12032
WWS_ENTRY = 0x0A00
WWS_FINGERPRINT = 0x75BFE68AE96D7577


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
    parser.add_argument("--sdk", type=Path, default=root.parent / "mlb 15 recomp" / "ps3recomp")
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


if __name__ == "__main__":
    main()
