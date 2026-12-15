"""Verify a pinned driver backup and compare desktop builds. No live target."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile


MARKER = b"~Module signature appended~\n"
DONGLE = "xone_dongle.ko"
XPAD = "xpad-noone.ko"
VARIANTS = ("upstream", "diag", "errors", "combined")
LIMIT = 32 << 20


def check(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def pinned(path, digest, limit=LIMIT):
    check(path.stat().st_size <= limit, "Input too large")
    data = path.read_bytes()
    check(sha(data) == digest, f"Digest mismatch for {path.name}")
    return data


def restore(data, manifest, root):
    """Withhold the signed dongle file, then recover it from the pinned tar."""
    expected = {}
    for row in manifest.decode("ascii").splitlines():
        digest, rel = row.split("  ", 1)
        check(
            re.fullmatch("[a-f0-9]{64}", digest) and rel not in expected,
            "Invalid manifest",
        )
        expected[rel] = digest
    check(not root.exists(), "Only restore into a fresh directory")
    root.mkdir(mode=0o700)
    seen = set()
    modes = {}
    pending = None
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        for item in archive:
            path = Path(item.name)
            check(
                not path.is_absolute()
                and ".." not in path.parts
                and str(path) == item.name,
                "Unsafe archive path",
            )
            if item.isdir():
                continue
            check(
                item.isreg()
                and item.name in expected
                and item.name not in seen
                and 0 <= item.size <= LIMIT,
                "Unexpected archive member",
            )
            seen.add(item.name)
            content = archive.extractfile(item).read()
            check(sha(content) == expected[item.name], "File hash mismatch")
            modes[item.name] = item.mode
            dest = root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            if path.name == DONGLE + ".zst":
                check(pending is None, "Ambiguous dongle copy")
                pending = dest, content
            else:
                with dest.open("xb") as out:
                    out.write(content)
    check(seen == set(expected) and pending, "Incomplete backup")
    dest, content = pending
    with dest.open("xb") as out:
        out.write(content)
    for rel, digest in expected.items():
        pinned(root / rel, digest)
    return modes


def split_module(data):
    check(
        data.endswith(MARKER) and len(data) > len(MARKER) + 12,
        "Missing Linux module signature",
    )
    end = len(data) - len(MARKER) - 12
    check(
        data[end : end + 8] == bytes([0, 0, 2, 0, 0, 0, 0, 0]),
        "Unsupported signature layout",
    )
    size = int.from_bytes(data[end + 8 : end + 12], "big")
    check(0 < size < end, "Invalid signature length")
    return data[: end - size], data[end - size : end]


def run(*argv):
    return subprocess.run(argv, check=True, stdout=subprocess.PIPE, timeout=30).stdout


def verify_signed(path, tmp, cert, *, expect_other_signer=False):
    payload, signature = split_module(run("zstd", "-dc", path))
    body = tmp / "module.elf"
    sig = tmp / "module.p7"
    body.write_bytes(payload)
    sig.write_bytes(signature)
    args = (
        "openssl",
        "cms",
        "-verify",
        "-binary",
        "-inform",
        "DER",
        "-in",
        sig,
        "-content",
        body,
        "-nointern",
        "-certfile",
        cert,
        "-CAfile",
        cert,
        "-purpose",
        "any",
        "-out",
        os.devnull,
    )
    if expect_other_signer:
        result = subprocess.run(
            args, capture_output=True, timeout=30, env={**os.environ, "LC_ALL": "C"}
        )
        check(
            result.returncode == 4 and b"signer certificate not found" in result.stderr,
            "Expected a different signer, not a valid signature or another error",
        )
    else:
        run(*args)
    return payload


def embedded_certificate(image, sections, symbols):
    """Read one DER certificate from the pinned x86-64 Valve image."""
    locations = {}
    for row in symbols.splitlines():
        cols = row.split()
        if len(cols) == 8 and cols[-1] in (
            "system_certificate_list",
            "system_certificate_list_size",
        ):
            check(cols[-1] not in locations, "Duplicate certificate symbol")
            locations[cols[-1]] = (cols[6], int(cols[1], 16))
    check(len(locations) == 2, "Missing certificate symbols")
    index, start = locations["system_certificate_list"]
    size_index, end = locations["system_certificate_list_size"]
    check(index.isdigit() and index == size_index, "Invalid certificate section")
    match = re.search(
        rf"^\s*\[\s*{index}\]\s+\.init\.data\s+PROGBITS\s+"
        r"([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)\b",
        sections,
        re.M,
    )
    check(match, "No matching initialization section")
    base, offset, length = (int(n, 16) for n in match.groups())
    check(
        base <= start < end <= base + length - 8 and offset + length <= len(image),
        "Certificate list outside image section",
    )
    pos = offset + end - base
    size = int.from_bytes(image[pos : pos + 8], "little")
    check(0 < size <= end - start, "Invalid certificate list size")
    return image[offset + start - base : offset + start - base + size]


def signing_controls(directory, kernel, root, tmp, dkms_cert):
    """Offline positive and negative controls, independent of runtime trust."""
    profiles = json.loads(Path(__file__).with_name("driver-controls.json").read_text())
    check(kernel in profiles, "No pinned control set for this kernel")
    profile = profiles[kernel]
    image = tmp / "vmlinux"
    data = pinned(directory / image.name, profile["image_sha256"], 128 << 20)
    image.write_bytes(data)
    check(
        re.findall(rb"Build ID: ([0-9a-f]+)", run("readelf", "-n", image))
        == [profile["build_id"].encode()],
        "Kernel control build ID mismatch",
    )
    certificate = embedded_certificate(
        data,
        run("readelf", "-SW", image).decode(),
        run("readelf", "-sW", image).decode(),
    )
    check(sha(certificate) == profile["certificate_sha256"], "Kernel signer changed")
    der = tmp / "builtin.der"
    der.write_bytes(certificate)
    builtin = tmp / "builtin.pem"
    run("openssl", "x509", "-inform", "DER", "-in", der, "-out", builtin)
    check(
        run("openssl", "x509", "-in", builtin, "-outform", "DER") == certificate,
        "Expected exactly one built-in certificate",
    )
    for name in ("rfkill", "cfg80211"):
        module = tmp / f"{name}.ko.zst"
        module.write_bytes(pinned(directory / module.name, profile["modules"][name]))
        check(metadata(module, kernel)["name"] == name, "Wrong control module")
        verify_signed(module, tmp, builtin)
        verify_signed(module, tmp, dkms_cert, expect_other_signer=True)
    # compare() has already verified these same recovered files with dkms_cert.
    for name in (DONGLE, XPAD):
        module = root / "usr/lib/modules" / kernel / "updates/dkms" / (name + ".zst")
        verify_signed(module, tmp, builtin, expect_other_signer=True)
    return dict(**profile, different_signers_confirmed=True)


def metadata(path, kernel):
    fields = {}
    for field in ("name", "vermagic", "srcversion", "depends"):
        fields[field] = run("modinfo", "-F", field, path).decode().strip()
    check(
        fields["vermagic"].startswith(kernel + " ") and fields["srcversion"],
        f"Invalid module metadata for {path}",
    )
    return fields


def compare(root, builds, kernel, tmp, cert):
    modules = root / "usr/lib/modules" / kernel / "updates/dkms"
    saved = {p.stem: p for p in modules.glob("*.ko.zst")}
    check(
        len(saved) == 10 and DONGLE in saved and XPAD in saved,
        "Expected ten saved modules",
    )
    check(set(root.rglob("*.ko.zst")) == set(saved.values()), "Unexpected kernel tree")
    expected = set(saved) - {XPAD}
    for variant in (*VARIANTS, "xpad"):
        files = {p.name for p in (builds / variant / "stripped").glob("*.ko")}
        check(
            files == ({XPAD} if variant == "xpad" else expected),
            f"Wrong module set for {variant}",
        )
    results = {}
    for name, path in sorted(saved.items()):
        payload = verify_signed(path, tmp, cert)
        original = metadata(path, kernel)
        digests = {}
        for variant in ("xpad",) if name == XPAD else VARIANTS:
            test = builds / variant / "stripped" / name
            data = test.read_bytes()
            info = metadata(test, kernel)
            changed = name == DONGLE and variant != "upstream"
            check(
                (data != payload) == changed,
                f"Unexpected binary comparison for {variant}/{name}",
            )
            check(
                (info["srcversion"] != original["srcversion"]) == changed,
                f"Unexpected source version for {variant}/{name}",
            )
            for key in ("name", "vermagic", "depends"):
                check(info[key] == original[key], f"{key} changed for {variant}/{name}")
            digests[variant] = sha(data)
        if name == DONGLE:
            check(len(set(digests.values())) == len(VARIANTS), "Duplicate dongle build")
        results[name] = dict(
            metadata=original,
            signed_archive_member=sha(path.read_bytes()),
            signed_payload=sha(payload),
            desktop=digests,
        )
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for label in ("archive", "manifest", "certificate"):
        parser.add_argument("--" + label, required=True, type=Path)
        parser.add_argument("--" + label + "-sha256", required=True)
    parser.add_argument("--kernel", required=True)
    parser.add_argument("--builds", type=Path, required=True)
    parser.add_argument(
        "--kernel-controls",
        type=Path,
        help="Directory with pinned vmlinux, rfkill.ko.zst and cfg80211.ko.zst",
    )
    args = parser.parse_args()
    check(os.geteuid() != 0, "Use an ordinary desktop account")
    check(re.fullmatch(r"[0-9][a-zA-Z0-9._+-]*", args.kernel), "Invalid kernel release")
    with tempfile.TemporaryDirectory() as work:
        tmp = Path(work)
        root = tmp / "restore"
        modes = restore(
            pinned(args.archive, args.archive_sha256),
            pinned(args.manifest, args.manifest_sha256),
            root,
        )
        der = tmp / "cert.der"
        der.write_bytes(pinned(args.certificate, args.certificate_sha256))
        cert = tmp / "cert.pem"
        run("openssl", "x509", "-inform", "DER", "-in", der, "-out", cert)
        results = compare(root, args.builds, args.kernel, tmp, cert)
        extra = {}
        if args.kernel_controls:
            extra["signing_controls"] = signing_controls(
                args.kernel_controls, args.kernel, root, tmp, cert
            )
        print(
            json.dumps(
                dict(
                    kernel=args.kernel,
                    files=len(modes),
                    unsafe_modes={
                        name: oct(mode) for name, mode in modes.items() if mode & 0o022
                    },
                    modules=results,
                    **extra,
                ),
                sort_keys=True,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
