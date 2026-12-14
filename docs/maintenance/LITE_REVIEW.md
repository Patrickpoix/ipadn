# Lite / LiveContainer maintenance review

## Scope
- Base: upstream v2.3.5 app sources, plus the upstream archive documentation changes on main (`40aa8ddc76ed06d63d7707a303c4af8674d258c5`). Keep the original release as the comparison artifact; no new release is published.
- Lite has no Live Activity/widget extension. Previously its download preference defaulted to enabled and the unsupported setting and ActivityKit requests remained reachable. Reuse existing installed-variant and LiveContainer detection instead of adding a separate setting or changing saved user preferences.
- Changes: `iPadn-iOS/iPadn/Services/AppUpdateService.swift` (capability gate), `DownloadActivity.swift` (skip unsupported subscription), `DownloadManager.swift` (effective download activity setting), `OnDevicePairing.swift` (skip unsupported ActivityKit request; existing notification fallback remains), `iPadn-iOS/iPadn/Views/SettingsView.swift` (hide unsupported toggle). Preserve regular download, automatic installation, pairing and background-task behavior. No authentication, DRM, authorization, server, or signing changes.

## Verification
- PASS: `git diff --check`; Swift 6.4.3 `swiftc -frontend -parse` on all five changed Swift files.
- Initial project verifier failed because generated SAPRuntime resources were absent; ran upstream `scripts/assemble_runtime.py` (9 local resources validated) then `scripts/verify_project.py`: PASS, 108 Swift files, project graph, referenced resources, versions, localization and bundled-resource checks.
- Baseline only: official v2.3.5 Lite release downloaded from upstream; release digest matched, `scripts/verify_ipa.py --lite --min-sdk 26.0 --require-high-refresh` passed, including native installer and Mac PKG bridge. This is NOT a build of the changes.
- Attempted local `xtool dev build --ipa -c release`: exit 1, `Could not find Package.swift in this directory` (public tag omits the local build configuration). NOT RUN: complete Swift typecheck/link, Xcode/XCTest/simulator, device launch or account authorization for the changed build. No Actions runs requested or enabled. No unrelated regression suite.

## Remaining work and boundaries
- Public tag excludes the local `Package.swift`, `xtool.yml`, and post-build scripts referenced in BUILDING.md. Official full-feature build uses Xcode, Rust native installer and Go/CMake Mac PKG bridge. Reconstruct a supported local build path and validate feature parity before producing a custom IPA; do not replace the custom build with an official binary or publish an unverified artifact.
- The vendor provenance documents acknowledge that complete license grants for some binary authentication runtime components have not been established. Resource digest checks confirm expected bytes, not source-level safety. Review those components before using a primary account or redistributing a modified binary. No credentials or pairing files were accessed.
- Next: read `iPadn-iOS/BUILDING.md`, `scripts/build_unsigned_ipa.sh`, `scripts/build_native_install.sh`, `scripts/build_mac_pkg_bridge.sh` (scripts under iPadn-iOS), and this note. Test standard vs Lite vs LiveContainer on a device, including notification fallback and actual downloads/installation. Measure performance before claiming savings.
