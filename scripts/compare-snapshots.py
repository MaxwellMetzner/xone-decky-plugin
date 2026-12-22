"""Compare two saved observations without connecting to the Deck."""

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import uuid


DRIVER_BUILDS = json.loads(Path(__file__).with_name("driver-builds.json").read_text())


def driver_reference(snapshot):
    """A local build match is evidence of revision, not a signature check."""
    driver = snapshot.get("loaded_driver") or {}
    matches = [
        build
        for build in DRIVER_BUILDS
        if build["kernel"] == snapshot["kernel"]
        and build["build_id"] == driver.get("build_id")
        and build["srcversion"] == driver.get("srcversion")
    ]
    if len(matches) != 1:
        return None
    return {
        key: matches[0][key] for key in ("base_commit", "patch_tips", "payload_sha256")
    }


def driver_change(before, after, same_boot):
    first, second = (s.get("loaded_driver") or {} for s in (before, after))
    keys = ("build_id", "srcversion")
    if before["kernel"] != after["kernel"] or any(
        first.get(k) and second.get(k) and first[k] != second[k] for k in keys
    ):
        return "different_build"
    if (
        same_boot
        and first.get("inode")
        and second.get("inode")
        and first["inode"] != second["inode"]
    ):
        return "new_module_instance"
    if not all(d.get(k) for d in (first, second) for k in keys):
        return "unknown"
    return "same_build"


def topology_change(before, after, same_boot):
    first, second = (s.get("usb_topology") for s in (before, after))
    if not first or not second:
        return "unknown"

    def path(topology):
        return topology["port"], [
            (h["port"], h["vendor"], h["product"]) for h in topology["hubs"]
        ]

    if path(first) != path(second):
        return "different_path"
    if same_boot and first["hubs"] != second["hubs"]:
        return "new_hub_instance"
    return "same_path"


def read_snapshot(path):
    data = path.read_bytes()
    report = json.loads(data)
    snapshot = report["snapshot"]
    if report["schema_version"] != 1 or snapshot["schema_version"] != 1:
        raise ValueError("Unsupported diagnostic schema")
    return snapshot, hashlib.sha256(data).hexdigest()


def observation(snapshot):
    return {
        "id": snapshot["snapshot_id"],
        "timestamp": snapshot["timestamp"],
        "boot": snapshot["boot_id"],
        "kernel": snapshot["kernel"],
        "plugin_commit": snapshot["plugin_commit"],
        "loaded_driver": snapshot.get("loaded_driver"),
        "driver_reference": driver_reference(snapshot),
        "usb_topology": snapshot.get("usb_topology"),
        "adapters": snapshot["adapters"],
        "codes": {key: value["code"] for key, value in snapshot["layers"].items()},
    }


def compare(before, after):
    start, end = (datetime.fromisoformat(s["timestamp"]) for s in (before, after))
    if start.tzinfo is None or end.tzinfo is None or end <= start:
        raise ValueError("Provide distinct, chronological captures with time zones")
    if before["snapshot_id"] == after["snapshot_id"]:
        raise ValueError("Both files contain the same observation")
    same_boot = bool(
        before["boot_id"]
        and after["boot_id"]
        and uuid.UUID(before["boot_id"]) == uuid.UUID(after["boot_id"])
    )
    result = {
        "before": observation(before),
        "after": observation(after),
        "interval_seconds": (end - start).total_seconds(),
        "instance": "unknown",
        "driver_comparison": driver_change(before, after, same_boot),
        "topology_comparison": topology_change(before, after, same_boot),
        "newly_reported_events": None,
    }
    if not before["boot_id"] or not after["boot_id"]:
        return result
    if not same_boot:
        result["instance"] = "different_boot"
        return result
    for snapshot in (before, after):
        if (
            len(snapshot["adapters"]) != 1
            or snapshot["layers"]["usb"]["code"] != "ADAPTER_PRESENT"
        ):
            return result
        adapter = snapshot["adapters"][0]
        if any(
            adapter.get(key) is None
            for key in ("port", "product", "bus", "device", "inode")
        ):
            return result
    if before["adapters"] != after["adapters"]:
        result["instance"] = "different_enumeration"
        return result
    result["instance"] = "same_enumeration"
    if result["driver_comparison"] in (
        "different_build",
        "new_module_instance",
    ) or result["topology_comparison"] in ("different_path", "new_hub_instance"):
        return result
    if any(
        s["kernel_log_status"] != "current enumeration matched" for s in (before, after)
    ):
        return result
    result["newly_reported_events"] = [
        event
        for event in after["kernel_events"]
        if event not in before["kernel_events"]
    ]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--case", required=True)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument(
        "--output", required=True, type=Path, help="new private run directory"
    )
    parser.add_argument("--source", choices=("mock", "hardware-replay"), required=True)
    args = parser.parse_args()
    try:
        manifest = json.loads(args.manifest.read_text())
        before, first_hash = read_snapshot(args.before)
        after, second_hash = read_snapshot(args.after)
        if not re.fullmatch("[0-9a-f]{40}", manifest["commit"]) or not re.fullmatch(
            "[0-9a-f]{64}", manifest["sha256"]
        ):
            raise ValueError("Invalid build identity")
        if any(s["plugin_commit"] != manifest["commit"] for s in (before, after)):
            raise ValueError("Capture commit differs from the specified build")
        result = compare(before, after)
        result.update(
            schema_version=1,
            case=args.case,
            source=args.source,
            artifact_sha256=manifest["sha256"],
            evidence_sha256=[first_hash, second_hash],
        )
        args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
        summary = args.output / "summary.json"
        with summary.open("x") as stream:
            json.dump(result, stream, indent=2)
            stream.write("\n")
        print(summary)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
