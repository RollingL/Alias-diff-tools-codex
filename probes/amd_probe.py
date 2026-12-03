"""Offline Windows deployment diagnostics for Alias OpenModel."""

import argparse
import functools
import hashlib
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
import time
import traceback
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from probe_report import pages, ram_label


HERE = Path(__file__).resolve().parent
CHECKS = tuple(f"P{number:02}" for number in range(1, 20))
REAL_CHECKS = {"P04", "P05", "P06", "P07", "P08", "P17", "P18", "P19"}
SOURCE_CHECKS = REAL_CHECKS | {"P09", "P10", "P13", "P14", "P16"}
COORDINATOR_CHECKS = {"P07", "P08", "P09", "P10", "P11", "P14", "P15", "P18", "P19"}
CONFIG_KEYS = ("alias_dir", "product_key", "product_version", "license_type")
SCENE_MODULES = {
    "P03": "geometry", "P04": "scene", "P05": "geometry", "P06": "scene",
    "P07": "scene", "P08": "scene", "P09": "writes", "P10": "writes",
    "P11": "writes", "P13": "geometry", "P14": "scene", "P15": "writes",
    "P17": "periodic", "P18": "subdiv", "P19": "writes",
}


def _atomic_write(path, data):
    temp = path.with_suffix(path.suffix + "." + uuid.uuid4().hex + ".tmp")
    temp.write_bytes(data)
    temp.replace(path)


def _json_write(path, value):
    _atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))


def _json_read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _options(config):
    args = SimpleNamespace(**config)
    for key in ("real_wire", "alias_dir"):
        value = getattr(args, key)
        if value:
            setattr(args, key, Path(value))
    return args


def _program():
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, str(Path(__file__).resolve())]


def _run_job(request_dir, request, timeout):
    request_dir.mkdir(parents=True, exist_ok=True)
    file = request_dir / f"{uuid.uuid4().hex}.json"
    _json_write(file, request)
    result = file.with_suffix(".result.json")
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    with file.with_suffix(".log").open("wb") as log:
        try:
            proc = subprocess.run(
                _program() + ["--_worker", str(file)],
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                timeout=timeout, env=env,
            )
        except subprocess.TimeoutExpired:
            return {"error": f"Probe worker timed out after {timeout:.0f} s."}
    if not result.exists():
        code = f"0x{proc.returncode & 0xffffffff:08X}" if os.name == "nt" else str(proc.returncode)
        return {"error": f"Probe worker exited ({code}); see the local worker log."}
    return _json_read(result)


def _scene_job(config, requests, deadline, path, reader, *, mode=None, work=None):
    job = {
        "kind": "scene", "config": config, "requests": str(requests),
        "wire": str(path) if path is not None else None,
        "reader": reader, "mode": mode, "work": str(work) if work else None,
    }
    for attempt in range(2):
        remaining = deadline - time.time() - 2
        if remaining < 1:
            raise TimeoutError("No time remaining for independent scene verification.")
        outcome = _run_job(requests, job, remaining)
        if not outcome.get("license_rejected") or attempt:
            break
        # The preceding scene worker may have just relinquished its license.
        time.sleep(1)
    if "error" in outcome:
        raise RuntimeError(outcome["error"])
    return outcome["value"]


def _worker(file):
    from probe_runtime import LicenseRejected, check_p01, check_p02, initialize, load_api

    request = _json_read(file)
    config = request["config"]
    options = _options(config)
    try:
        if request["kind"] == "scene":
            import probe_scene
            import probe_writes

            api = load_api(options)
            initialize(api, options)
            if request["wire"]:
                probe_scene.retrieve(api, Path(request["wire"]))
            reader = request["reader"]
            work = Path(request["work"]) if request["work"] else None
            if work:
                work.mkdir(parents=True, exist_ok=True)
            if reader == "signature":
                value = probe_scene.scene_signature(api, request["mode"])
            elif reader == "roundtrip_store":
                value = probe_scene.roundtrip_store(api, work)
            elif reader == "symmetry_signature":
                value = probe_scene.symmetry_signature(api)
            elif reader in ("subdiv_store_real", "subdiv_read_reopened"):
                import probe_subdiv_export

                value = getattr(probe_subdiv_export, reader)(api, work=work)
            else:
                if not reader.startswith("verify_"):
                    raise ValueError(f"Unknown scene reader: {reader}")
                value = getattr(probe_writes, reader)(api, work=work)
            outcome = {"value": value}
        else:
            check = request["check"]
            if check == "P01":
                status, lines = check_p01(options)
            elif check == "P02":
                status, lines = check_p02(options)
            elif check == "P16":
                from probe_native_sdk import check_p16

                status, lines = check_p16(options, Path(request["work"]))
            else:
                api = None
                if check in COORDINATOR_CHECKS:
                    # Windows OpenModel may allow only one licensed process at a time.
                    options.call_scene = functools.partial(
                        _scene_job, config, Path(request["requests"]), request["deadline"],
                    )
                    options.read_scene = lambda path, mode: options.call_scene(
                        path, "signature", mode=mode,
                    )
                else:
                    api = load_api(options)
                    initialize(api, options)
                if SCENE_MODULES[check] == "geometry":
                    import setup_geometry as checks
                elif SCENE_MODULES[check] == "scene":
                    import probe_scene as checks
                elif SCENE_MODULES[check] == "periodic":
                    import probe_periodic as checks
                elif SCENE_MODULES[check] == "subdiv":
                    import probe_subdiv_export as checks
                else:
                    import probe_writes as checks
                status, lines = getattr(checks, f"check_{check.lower()}")(
                    api, options, Path(request["work"]),
                )
            outcome = {"status": status, "lines": lines}
    except Exception as exc:
        traceback.print_exc()
        frames = traceback.extract_tb(exc.__traceback__)[-5:]
        outcome = {
            "error": f"{type(exc).__name__}: {exc}",
            "frames": [f"{Path(frame.filename).name}:{frame.lineno} {frame.name}" for frame in frames],
        }
        if isinstance(exc, LicenseRejected):
            outcome["license_rejected"] = True
    _json_write(file.with_suffix(".result.json"), outcome)


def _check(check, config, run, timeout):
    if check in REAL_CHECKS and not config["real_wire"]:
        return {"id": check, "status": "WARN", "lines": ["Skipped: no real .wire supplied."]}
    work = run / check
    work.mkdir()
    timeout = min(timeout, {"P01": 60, "P02": 120, "P16": 120}.get(check, timeout))
    try:
        outcome = _run_job(run / "workers", {
            "kind": "check", "check": check, "config": config, "work": str(work),
            "requests": str(run / "workers"), "deadline": time.time() + timeout,
        }, timeout + 3)
    except (OSError, ValueError) as exc:
        outcome = {"error": f"Worker output unavailable: {exc}"}
    if "error" in outcome:
        outcome = {"status": "FAIL", "lines": [outcome["error"], *outcome.get("frames", [])]}
    return {"id": check, **outcome}


def _manual_vred(run, results):
    from probe_subdiv_export import SUBDIV_WIRE
    from probe_writes import REAL_MERGED_WIRE, REAL_SUBTREE_WIRE, SYNTHETIC_PRUNED_WIRE, SYNTHETIC_SUBTREE_WIRE, TRIMMED_WIRE

    files = []
    synthetic = []
    p09 = run / "P09"
    try:
        outcomes = _json_read(p09 / "p09-artifacts.json") if "P09" in results else {}
    except (OSError, ValueError):
        outcomes = {}
    if isinstance(outcomes, dict):
        for name in (REAL_MERGED_WIRE, REAL_SUBTREE_WIRE, SYNTHETIC_PRUNED_WIRE, SYNTHETIC_SUBTREE_WIRE):
            artifact = p09 / name
            status = outcomes.get(name)
            if status in ("PASS", "WARN") and artifact.is_file() and artifact.stat().st_size:
                destination = synthetic if name in (SYNTHETIC_PRUNED_WIRE, SYNTHETIC_SUBTREE_WIRE) else files
                destination.append((artifact, status))
    for check, name in (("P18", SUBDIV_WIRE), ("P19", TRIMMED_WIRE)):
        artifact = run / check / name
        status = results.get(check)
        if status in ("PASS", "WARN") and artifact.is_file() and artifact.stat().st_size:
            files.append((artifact, status))
    if not files:
        files.extend(synthetic[:1])
    color = run / "P15" / "p15-diagnostic-colors.wire"
    if results.get("P15") == "PASS" and color.is_file() and color.stat().st_size:
        files.append((color, "PASS"))
    if not files:
        return ["VRED 2027.1 (manual): no artifact passed or partially passed OpenModel checks."]
    lines = ["VRED 2027.1 (manual; paths relative to probe_out)"]
    for item, status in files:
        note = " [部分通过 OpenModel 核对]" if status == "WARN" else ""
        checks = "导入 __ / 结构与变换 __ / 图层材质与纹理 __"
        if item == color:
            checks += " / 两种诊断色 __"
        elif item.name == SUBDIV_WIRE:
            checks += " / Subdiv 外观 __"
        elif item.name == TRIMMED_WIRE:
            checks += " / 裁剪边与孔洞 __"
        lines.extend([f"{item.relative_to(run.parent.parent)}{note}", checks])
    return lines


def _report(out, part, record=None):
    rendered = pages(record if record is not None else _json_read(out / "latest_report.json"))
    if part > len(rendered):
        raise ValueError(f"Only {len(rendered)} report part(s) are available.")
    parts = range(1, len(rendered) + 1) if record is not None and part == 1 else (part,)
    for index in parts:
        name = "probe_report.txt" if index == 1 else f"probe_report_part{index}.txt"
        report = out / name
        _atomic_write(report, rendered[index - 1])
        print(f"Report saved: {report}", flush=True)


def _redact(lines, real_wire):
    if not real_wire:
        return lines
    # Keep deployment-only input paths out of the shareable report.
    return [str(line).replace(str(real_wire), "<real-wire>") for line in lines]


@contextmanager
def _stage_wire(source, work):
    if source is None or str(source).isascii():
        yield source
        return
    if not str(work.resolve()).isascii():
        raise ValueError("OpenModel needs an ASCII staging path. Set --out to a directory with an ASCII path.")
    with TemporaryDirectory(prefix="input-", dir=work) as temporary:
        staged = Path(temporary) / "source.wire"
        shutil.copyfile(source, staged)
        yield staged


def run(args):
    out = args.out.resolve()
    if args.part is not None:
        _report(out, args.part)
        return 0

    real_wire = args.real_wire.resolve(strict=True) if args.real_wire else None
    if real_wire and (not real_wire.is_file() or real_wire.suffix.casefold() != ".wire"):
        raise ValueError("--real-wire must point to an existing .wire file.")
    config = {key: getattr(args, key) for key in CONFIG_KEYS}
    config["alias_dir"] = str(args.alias_dir.resolve()) if args.alias_dir else None
    config["real_wire"] = str(real_wire) if real_wire else None
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ-") + uuid.uuid4().hex[:8]
    work = out / "runs" / run_id
    work.mkdir(parents=True)
    build_file = HERE / "build_info.json"
    build = _json_read(build_file) if build_file.is_file() else {
        "version": "M0b-dev", "commit": "local", "built": "local",
    }
    record = {
        **build, "run_id": run_id,
        "runtime": f"{platform.python_implementation()} {platform.python_version()} {struct.calcsize('P') * 8}-bit",
        "os": platform.platform(), "ram": ram_label(),
        "config": hashlib.sha256(json.dumps(
            {key: config[key] for key in CONFIG_KEYS}, sort_keys=True,
        ).encode("utf-8")).hexdigest()[:16],
        "checks": [],
    }
    source = real_wire if SOURCE_CHECKS.intersection(args.checks) else None
    with _stage_wire(source, work) as native_source:
        config["real_wire"] = str(native_source) if native_source is not None else None
        if native_source is not None and native_source != real_wire:
            record["input_note"] = "Input: copied to a temporary ASCII path for OpenModel."
        for check in CHECKS:
            if check == "P12" or check not in args.checks:
                continue
            result = _check(check, config, work, args.timeout)
            _json_write(work / f"{check}.json", result)
            result["lines"] = _redact(_redact(result["lines"], native_source), real_wire)
            record["checks"].append(result)
            print(f"{check} {result['status']}", flush=True)
    if "P12" in args.checks:
        record["manual"] = _manual_vred(work, {r["id"]: r["status"] for r in record["checks"]})
        record["checks"].append({
            "id": "P12", "status": "WARN",
            "lines": ["Manual verification in VRED 2027.1 is required."],
        })
        print("P12 WARN", flush=True)
    record["checks"].sort(key=lambda row: row["id"])
    _json_write(work / "report.json", record)
    _json_write(out / "latest_report.json", record)
    _report(out, 1, record)
    return 1 if any(row["status"] == "FAIL" for row in record["checks"]) else 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 2 and argv[0] == "--_worker":
        _worker(Path(argv[1]))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real-wire", type=Path, help="Representative local Alias model")
    parser.add_argument("--out", type=Path, default=Path("probe_out"))
    parser.add_argument("--part", type=int, help="Render a report part from the last run")
    parser.add_argument("--alias-dir", type=Path, help="Override the Alias installation directory")
    parser.add_argument("--product-key", default="966S1")
    parser.add_argument("--product-version")
    parser.add_argument("--license-type")
    parser.add_argument("--checks", nargs="+", choices=CHECKS, default=CHECKS)
    parser.add_argument("--timeout", type=int, default=900, help="Seconds per check (default 900)")
    args = parser.parse_args(argv)
    if args.timeout < 1 or (args.part is not None and args.part < 1):
        parser.error("--timeout and --part must be positive")
    try:
        return run(args)
    except (OSError, ValueError) as exc:
        print(f"Probe error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
