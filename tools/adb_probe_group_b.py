#!/usr/bin/env python3
"""Read-only ADB device capability probe for Flexboard Group B features.

Inspects a connected Android device without modifying device state:
- Build properties (SDK_INT, release, manufacturer, brand, model, device)
- Target companion / system packages (aicore, tts, as, creativeassistant, customizationbundle, gboard)
- System features (PIXEL_2024_EXPERIENCE, PIXEL_2025_EXPERIENCE, AICORE, TRANSLATION)

Exits 0 on success, or 2 when no device in 'device' state is attached (0 with --allow-no-device).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Iterable, Optional

PACKAGE_SPECS = [
    ("com.google.android.aicore", 296390),
    ("com.google.android.tts", 210576393),
    ("com.google.android.as", None),
    ("com.google.android.apps.pixel.creativeassistant", None),
    ("com.google.android.apps.pixel.customizationbundle", None),
    ("com.google.android.inputmethod.latin", None),
]

TARGET_FEATURES = (
    "com.google.android.feature.PIXEL_2024_EXPERIENCE",
    "com.google.android.feature.PIXEL_2025_EXPERIENCE",
)

FEATURE_FILTER_RE = re.compile(r"(PIXEL_202\d|EXPERIENCE|AICORE|TRANSLAT)", re.IGNORECASE)
VERSION_CODE_RE = re.compile(r"\bversionCode=(\d+)")
VERSION_NAME_RE = re.compile(r"\bversionName=([^\s]+)")
ENABLED_RE = re.compile(r"\benabled=(\d+)")
HIDDEN_RE = re.compile(r"\bhidden=(true|false)\b")


def resolve_adb(repo_root: Optional[Path] = None) -> str:
    env_adb = os.environ.get("ADB")
    if env_adb:
        return env_adb
    root = repo_root or Path(__file__).resolve().parents[1]
    for rel in ("platform-tools/adb.exe", "platform-tools/adb"):
        candidate = root / rel
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("adb")
    if found:
        return found
    raise FileNotFoundError("adb executable not found (checked ADB env, platform-tools/, PATH)")


def parse_devices_output(text: str) -> list[dict[str, str]]:
    devices: list[dict[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("List of devices attached") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        info = {"serial": serial, "state": state}
        for tok in parts[2:]:
            if ":" in tok:
                k, v = tok.split(":", 1)
                info[k] = v
        devices.append(info)
    return devices


def parse_package_dump(
    package: str,
    dump_text: str,
    min_version_code: Optional[int] = None,
) -> dict[str, object]:
    if not dump_text or f"Unable to find package: {package}" in dump_text:
        return {
            "package": package,
            "installed": False,
            "version_code": None,
            "version_name": None,
            "is_stub": False,
            "meets_min_version": False if min_version_code is not None else None,
            "enabled": None,
        }

    # First occurrence belongs to the active installed package (before hidden system package).
    vc_match = VERSION_CODE_RE.search(dump_text)
    vn_match = VERSION_NAME_RE.search(dump_text)
    if not vc_match and not vn_match:
        return {
            "package": package,
            "installed": False,
            "version_code": None,
            "version_name": None,
            "is_stub": False,
            "meets_min_version": False if min_version_code is not None else None,
            "enabled": None,
        }

    version_code = int(vc_match.group(1)) if vc_match else None
    version_name = vn_match.group(1) if vn_match else None
    is_stub = bool(version_name and "stub" in version_name.lower())
    meets_min = (
        None
        if min_version_code is None
        else (version_code is not None and version_code >= min_version_code)
    )
    en_match = ENABLED_RE.search(dump_text)
    enabled = int(en_match.group(1)) if en_match else None
    hid_match = HIDDEN_RE.search(dump_text)
    hidden = (hid_match.group(1) == "true") if hid_match else False

    return {
        "package": package,
        "installed": True,
        "version_code": version_code,
        "version_name": version_name,
        "is_stub": is_stub,
        "meets_min_version": meets_min,
        "enabled": enabled,
        "hidden": hidden,
    }


def parse_features(features_text: str) -> dict[str, object]:
    present: set[str] = set()
    for raw in features_text.splitlines():
        line = raw.strip()
        if line.startswith("feature:"):
            name = line[len("feature:"):].split("=", 1)[0].strip()
            if name:
                present.add(name)

    target_status = {feat: (feat in present) for feat in TARGET_FEATURES}
    matched = sorted(f for f in present if FEATURE_FILTER_RE.search(f))
    return {
        "targets": target_status,
        "matched": matched,
    }


def run_adb(adb: str, args: Iterable[str], serial: Optional[str] = None) -> str:
    cmd = [adb]
    if serial:
        cmd += ["-s", serial]
    cmd += list(args)
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 and not proc.stdout.strip():
        raise RuntimeError(proc.stderr.strip() or f"adb exited with {proc.returncode}: {' '.join(cmd)}")
    return proc.stdout


def probe_device(adb: str, serial: str) -> dict[str, object]:
    prop_keys = [
        "ro.build.version.sdk",
        "ro.build.version.release",
        "ro.product.manufacturer",
        "ro.product.brand",
        "ro.product.model",
        "ro.product.device",
    ]
    props = {}
    for key in prop_keys:
        props[key] = run_adb(adb, ["shell", "getprop", key], serial=serial).strip()

    packages = []
    for pkg, min_vc in PACKAGE_SPECS:
        dump = run_adb(adb, ["shell", "dumpsys", "package", pkg], serial=serial)
        packages.append(parse_package_dump(pkg, dump, min_version_code=min_vc))

    features_raw = run_adb(adb, ["shell", "pm", "list", "features"], serial=serial)
    features = parse_features(features_raw)

    return {
        "serial": serial,
        "props": props,
        "packages": packages,
        "features": features,
    }


def format_markdown_report(result: dict[str, object]) -> str:
    props = result["props"]
    packages = result["packages"]
    features = result["features"]

    lines = [
        f"### ADB Device Probe (`{result['serial']}`)",
        "",
        f"- **Device:** `{props.get('ro.product.manufacturer', '')}` `{props.get('ro.product.model', '')}` "
        f"(`{props.get('ro.product.device', '')}`), Android `{props.get('ro.build.version.release', '')}` "
        f"(SDK `{props.get('ro.build.version.sdk', '')}`)",
        "",
        "| Package | Installed | versionCode | versionName | Notes |",
        "|---|---|---|---|---|",
    ]
    for pkg in packages:
        notes = []
        if pkg["is_stub"]:
            notes.append("STUB")
        if pkg["meets_min_version"] is True:
            notes.append("meets min version")
        elif pkg["meets_min_version"] is False and pkg["installed"]:
            notes.append("BELOW min version")
        if pkg.get("hidden"):
            notes.append("hidden=true")
        lines.append(
            f"| `{pkg['package']}` | {pkg['installed']} | {pkg['version_code'] or '-'} | "
            f"`{pkg['version_name'] or '-'}` | {', '.join(notes) or '-'} |"
        )

    lines.append("")
    lines.append("**Target Features:**")
    for feat, ok in features["targets"].items():
        lines.append(f"- `{feat}`: `{ok}`")
    if features["matched"]:
        lines.append(f"- Matched Pixel/AI/Translation features: {', '.join(f'`{f}`' for f in features['matched'])}")
    else:
        lines.append("- Matched Pixel/AI/Translation features: none")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", help="Specific ADB device serial to probe")
    parser.add_argument(
        "--allow-no-device",
        action="store_true",
        help="Exit 0 instead of 2 when no online Android device is attached",
    )
    args = parser.parse_args(argv)

    adb = resolve_adb()
    devices_out = run_adb(adb, ["devices", "-l"])
    devices = parse_devices_output(devices_out)
    online = [d for d in devices if d["state"] == "device"]

    if args.serial:
        online = [d for d in online if d["serial"] == args.serial]

    if not online:
        print("No online ADB device attached (`adb devices -l` returned 0 devices in 'device' state).")
        if devices:
            for d in devices:
                print(f"  - {d['serial']}: {d['state']}")
        return 0 if args.allow_no_device else 2

    serial = online[0]["serial"]
    result = probe_device(adb, serial)
    print(format_markdown_report(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
