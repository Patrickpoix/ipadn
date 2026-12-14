#!/usr/bin/env python3
"""Build the public Lite app with xtool on Linux/WSL, using a separate scratch tree.

The public Xcode target is the source inventory. The verified upstream IPA is
used ONLY for Xcode-compiled artwork and localization, not its executable.
This is an iOS-focused build: the macOS PKG bridge is not built on Linux.
"""
import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
IOS = ROOT / "iPadn-iOS"
APP = IOS / "iPadn"
PREFIX = "Payload/iPadn.app/"
REFERENCE_TAG = "v2.3.5"


def run(*args, cwd=ROOT, env=None):
    subprocess.run([str(a) for a in args], cwd=cwd, env=env, check=True)


def capture(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True).strip()


def write(path, data):
    if not path.exists() or path.read_bytes() != data:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def sync_sources(stage):
    target = stage / "Sources/iPadn"
    sources = {p.relative_to(APP): p for p in APP.rglob("*.swift")}
    sources[Path("SigningCapability.swift")] = IOS / "TestFlightKit/SigningCapability.swift"
    for rel, src in sources.items():
        write(target / rel, src.read_bytes())
    for path in target.rglob("*.swift"):
        if path.relative_to(target) not in sources:
            path.unlink()
    core = IOS / "FairPlayCore"
    for file in core.rglob("*"):
        if file.is_file():
            write(stage / "Sources/FairPlayCore" / file.relative_to(core), file.read_bytes())
    print(f"Staged {len(sources)} Swift files and FairPlayCore", flush=True)


def prepare_manifest(stage, dependency, native, sdk_root):
    # xtool 1.x on Linux omits -isysroot at clang link time (upstream #351/#452).
    # Use the actual installed SDK, not a synthetic LC_BUILD_VERSION patch.
    flags = ["-Xlinker", "-weak_framework", "-Xlinker", "Translation",
             "-Xclang-linker", "-isysroot", "-Xclang-linker", str(sdk_root)]
    if native:
        flags += ["-Xlinker", "-force_load", "-Xlinker", str(native), "-Xlinker", "-export_dynamic"]
    settings = ".unsafeFlags(" + json.dumps(flags) + ")"
    if native:
        settings += ', .linkedLibrary("resolv"), .linkedLibrary("iconv")'
    manifest = f'''// swift-tools-version: 6.0
import PackageDescription
let package = Package(
    name: "iPadn",
    platforms: [.iOS(.v16)],
    products: [.library(name: "iPadn", targets: ["iPadn"])],
    dependencies: [.package(path: {json.dumps(str(dependency))})],
    targets: [
        .target(name: "FairPlayCore", publicHeadersPath: "include"),
        .target(name: "iPadn", dependencies: ["FairPlayCore", .product(name: "ZIPFoundation", package: {json.dumps(dependency.name.lower())})],
                linkerSettings: [{settings}])
    ],
    swiftLanguageModes: [.v5]
)
'''
    write(stage / "Package.swift", manifest.encode())
    write(stage / "xtool.yml", b"version: 1\nbundleID: app.local.iPadn\n")


def prepare_dependency(stage, archive):
    # Match the exact upstream Xcode dependency.
    version = re.search(r'repositoryURL = "https://github.com/weichsel/ZIPFoundation.git";\s+requirement = \{\s+kind = exactVersion;\s+version = ([\d.]+);',
                        (IOS / "iPadn.xcodeproj/project.pbxproj").read_text()).group(1)
    dependency = stage / f"ZIPFoundation-{version}"
    if not (dependency / "Package.swift").is_file():
        with tarfile.open(archive) as src:
            src.extractall(stage, filter="data")
    if not (dependency / "Package.swift").is_file():
        raise SystemExit(f"Expected ZIPFoundation {version} source archive")
    return dependency


def validate_reference(reference):
    # Compiled .car and .strings can only be reused while their source files
    # are identical to the reference release. Never silently ship stale UI.
    resource_paths = ["iPadn-iOS/iPadn/Resources", "iPadn-iOS/iPadn/Info.plist"]
    # Windows checkouts may convert LF to CRLF; compare normalized content.
    diff = subprocess.run(["git", "diff", "--ignore-cr-at-eol", "--quiet", REFERENCE_TAG, "--", *resource_paths], cwd=ROOT)
    if diff.returncode != 0:
        raise SystemExit("Xcode resource inputs changed or comparison failed; rebuild them with Xcode")
    run(sys.executable, IOS / "scripts/verify_ipa.py", "--lite", "--min-sdk", "26.0",
        "--require-high-refresh", reference)


def build_native(stage, vendor):
    env = dict(os.environ, CARGO_TARGET_DIR=str(stage / "native-work"),
               IPHONEOS_DEPLOYMENT_TARGET="16.0")
    env.setdefault("CC", "clang")
    env.setdefault("CXX", "clang++")
    env.setdefault("CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER", "clang")
    cargo = ["cargo"]
    if vendor:
        cargo += ["--config", 'source.crates-io.replace-with="local-vendor"',
                  "--config", "source.local-vendor.directory=" + json.dumps(str(vendor.resolve()))]
    run(*cargo, "build", *(["--offline"] if vendor else []), "--manifest-path", IOS / "NativeInstall/Cargo.toml",
        "--locked", "--release", "--target", "aarch64-apple-ios", env=env)
    archive = stage / "native-work/aarch64-apple-ios/release/libipadn_native.a"
    if not archive.is_file():
        raise SystemExit("NativeInstall archive missing")
    return archive


def package(stage, reference, native, out):
    built = stage / "xtool/iPadn.app"
    if not (built / "Info.plist").is_file():
        raise SystemExit("xtool did not create the expected app bundle")
    info = plistlib.loads((built / "Info.plist").read_bytes())
    executable = built / info["CFBundleExecutable"]
    if not executable.is_file():
        raise SystemExit("xtool executable missing")
    with zipfile.ZipFile(reference) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        original = plistlib.loads(src.read(PREFIX + "Info.plist"))
        # Keep actual compiler/build identity. Reuse production application
        # metadata and icon declarations, excluding Xcode's build-machine tags.
        for key, value in original.items():
            if not (key.startswith("DT") or key.startswith("iPadn") or key == "BuildMachineOSBuild"):
                info[key] = value
        info["CFBundleExecutable"] = executable.name
        # Same upstream marketing version, distinguish the local build.
        info["CFBundleVersion"] = str(int(original["CFBundleVersion"]) + 1)
        dst.writestr(PREFIX + "Info.plist", plistlib.dumps(info))
        dst.write(executable, PREFIX + executable.name)
        for name in src.namelist():
            if not name.startswith(PREFIX) or name.endswith("/"):
                continue
            rel = name[len(PREFIX):]
            parts = Path(rel).parts
            if rel == "Assets.car" or (len(parts) == 1 and rel.startswith("AppIcon") and rel.endswith(".png")) or (len(parts) == 2 and parts[0].endswith(".lproj") and Path(rel).suffix in (".strings", ".stringsdict")):
                dst.writestr(name, src.read(name))
        resources = APP / "Resources"
        for name in ("SAPRuntime", "RevealAnimations", "PrivacyInfo.xcprivacy", "app-name-directory.json", "ZIPFoundation-MIT.txt"):
            p = resources / name
            for file in ([p] if p.is_file() else sorted(p.rglob("*"))):
                if file.is_file():
                    dst.write(file, PREFIX + file.relative_to(resources).as_posix())
        for file in resources.glob("*.lproj/AppShortcuts.strings"):
            dst.write(file, PREFIX + file.relative_to(resources).as_posix())
        if native:
            dst.write(IOS / "NativeInstall/LICENSE-idevice.txt", PREFIX + "idevice-MIT.txt")
    # Do not rewrite Mach-O SDK markers: verifier must see the actual linker output.
    env = dict(os.environ, IPADN_REQUIRE_NATIVE="1")
    run(sys.executable, IOS / "scripts/verify_ipa.py", "--lite", "--min-sdk", "26.0",
        "--require-high-refresh", out, env=env)
    print(f"Unsigned iOS-focused Lite IPA: {out}", flush=True)
    print("Mac PKG bridge unavailable; device behavior not yet verified.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", type=Path, required=True, help="Scratch directory outside the checkout")
    parser.add_argument("--zipfoundation", type=Path, required=True, help="Pinned upstream source tarball")
    parser.add_argument("--reference-ipa", type=Path, help="Verified official Lite IPA of v2.3.5")
    parser.add_argument("--compile-only", action="store_true", help="Compile Swift/C without creating a deployable IPA")
    parser.add_argument("--ios-only", action="store_true", help="Explicitly omit the macOS PKG bridge")
    parser.add_argument("--cargo-vendor", type=Path, help="Optional offline cargo vendor directory")
    parser.add_argument("--sdk-bundle", type=Path, default=Path.home() / ".swiftpm/swift-sdks/darwin.artifactbundle",
                        help="Installed xtool Darwin SDK artifact bundle")
    args = parser.parse_args()
    stage = args.stage.resolve()
    if stage == ROOT or ROOT in stage.parents:
        parser.error("Use a scratch directory outside the checkout")
    stage.mkdir(parents=True, exist_ok=True)
    if not args.compile_only:
        if not args.ios_only:
            parser.error("WSL packages require --ios-only (no macOS PKG bridge)")
        if not args.reference_ipa:
            parser.error("--reference-ipa is required to package")
        validate_reference(args.reference_ipa.resolve())
        run(sys.executable, IOS / "scripts/assemble_runtime.py")
    sync_sources(stage)
    dependency = prepare_dependency(stage, args.zipfoundation.resolve())
    native = None if args.compile_only else build_native(stage, args.cargo_vendor)
    sdk_info = json.loads((args.sdk_bundle / "swift-sdk.json").read_text())
    sdk_root = args.sdk_bundle / sdk_info["targetTriples"]["arm64-apple-ios"]["sdkRootPath"]
    if not (sdk_root / "SDKSettings.json").is_file():
        raise SystemExit("Missing actual iPhoneOS SDKSettings.json")
    prepare_manifest(stage, dependency, native, sdk_root.resolve())
    run("xtool", "dev", "build", "-c", "release", cwd=stage)
    if args.compile_only:
        print("Compile-only .app; not a complete installable artifact.", flush=True)
    else:
        package(stage, args.reference_ipa.resolve(), native, stage / "iPadn-lite-local-unsigned.ipa")


if __name__ == "__main__":
    main()
