# Release files

This page gives repository-local release verification instructions. The complete release procedure
lives in the wiki:

- [Wiki: Release files](https://github.com/MinorGlitch/ethernity/wiki/Release-Artifacts)
- [1.2 release notes and publication status](releases/1.2.0.md)

## Files in each release

A release has 16 files:

- an archive for each system, a `.zip` or `.tar.gz` file
- the desktop and Linux packages described below
- `ethernity-source-vX.Y.Z.tar.gz`, the Python wheel and `install.sh`
- `ethernity-vX.Y.Z-sboms.zip`, with a CycloneDX software bill of materials, or SBOM, for each
  archive and for the source
- `SHA256SUMS`, with the checksum of every other file
- `SHA256SUMS.sigstore.json`, the Sigstore signature of that list

One signature covers the whole release: it proves who made the list, and the list identifies each
file.

The tagged source archive is built after injecting the generated recovery-kit bundles and includes
the frozen extension test PDFs used by the Homebrew formula. Homebrew must use this
release archive rather than GitHub's automatically generated tag archive.

Starting with 1.2, native archives cover Apple silicon macOS, Linux x64 and ARM64, and Windows
x64. Native Intel Mac archives and Homebrew bottles are no longer built. Intel Mac users can
use the [Python installation route](install.md#python-users), which is not tested on Intel macOS
in CI. Previously published release assets remain unchanged.

The `install.sh` in a release installs that version. The script always checks the archive checksum
and can also require the signature. The README runs `install.sh` from `master`, so a fix to it
reaches users without a release. It finds the latest version from the file names in `SHA256SUMS`,
so keep those names stable. See [installation](install.md).

Desktop downloads are `ethernity-vX.Y.Z-windows-x64-setup.exe` and
`ethernity-vX.Y.Z-macos-arm64.dmg`. They reuse the
platform's PyInstaller analysis and runtime; a windowless launcher opens the local browser app.
The corresponding archive SBOM describes their shared runtime dependencies. It does not inventory
the Inno Setup installer engine. Its compiler is pinned and checksum-verified in the native build job.

Linux releases also include a `.deb` and an `.rpm` for x64 and ARM64. They contain the same
PyInstaller files as the archive, whose SBOM describes them.
`packaging/linux/nfpm.yaml` defines both; [nFPM](https://nfpm.goreleaser.com/) builds them and is
pinned and checksum-verified in the native build job. They require only glibc 2.35 and recommend
`xdg-utils`. The packages carry no GPG signature and add no package repository.

Packages include the template fonts and their license notices. PDFs embed subsets of those fonts;
users do not need to install matching system fonts to view or print them.

Packages also include the local assets for `ethernity --web`. Browser mode uses the same app as
the terminal launcher and needs no extra downloads. Native package smoke checks open a real
browser session over its WebSocket and verify that disconnecting stops its app process.
Desktop checks also launch through macOS Launch Services or the Windows windowless executable and
verify that the server stays available after its tabs close, reopens a session, and exits through
Quit with its child processes cleaned up. Desktop protocol tests also hold a file commit open
while disconnecting or quitting, then verify that the write completes before shutdown.
These tests run Textual's blocking Windows pipe reader on every platform as well as the native
reader, so a missing pipe close can be reproduced locally. Once a shutdown was asked for, no run
starts and no other screen takes input.
The terminal browser command stays running until stopped explicitly.

SBOMs are platform-specific. The release workflow scans each final archive with the
repository-pinned Anchore SBOM action and Syft version. It does not reuse a dependency manifest as
the SBOM for multiple release files.

## Release authorization

A release tag must resolve to a commit on `origin/master`, and that exact commit must have a
successful `push` run of `ci.yml` on `master`. Pull-request and manually dispatched CI runs do not
qualify a commit for release. A manually initiated release must dispatch the release job from
`master`. The job resolves the tag again immediately before publication and stops if it moved.

Required repository settings:

- protect `v*` tags against updates and deletion
- enable immutable GitHub Releases
- configure the `release` environment without required reviewers or self-approval restrictions
- restrict deployment branches/tags for that environment to the release policy

Each platform job builds, smoke-tests, and packages its binaries without release credentials.
The release does not apply Developer ID signing, macOS notarization, or Windows Authenticode
signing. No Apple or Windows signing certificates are required.

The `release` environment publishes the files and creates a keyless Sigstore signature of
`SHA256SUMS` using the GitHub Actions job identity. It does not sign the executables for macOS or
Windows. The `.sigstore.json` bundle contains the data needed to verify the list. The release does
not publish separate `.sig` and `.pem` files.

The `signatures` job uploads the signed list as `release-signed`, with the install script and the
SBOMs. The `release` job checks every file against that list before publication.

Publication starts as a draft and never overwrites files. Retrying a failed publication job
byte-compares existing files with the saved build artifacts and uploads only missing files to the
draft. A fresh run for an already-published release downloads it and verifies the signature and every
checksum instead of rebuilding. Missing, unexpected, or mismatched files stop publication. The job
publishes the release only when the exact set of files is present. A partial published release is
treated as an integrity failure, not repaired in place.

## Python and Windows package channels

The source job builds one wheel from the same source archive used by Homebrew, verifies its
contents, installs it with the locked dependencies, and runs the packaged recovery smoke test.
CI and release publication reuse that wheel. After a stable, non-draft GitHub release is
published, the PyPI job downloads and verifies the source archive and wheel from that release.
It restores the source archive's standard Python filename and publishes the same bytes with
`uv publish --trusted-publishing always`. It does not rebuild them. Upload retries use uv's
existing-file checks rather than overwriting distributions.

Before the first publication, configure a PyPI trusted publisher on `ethernity-backup`:

- GitHub owner: `MinorGlitch`
- Repository: `ethernity`
- Workflow: `pyinstaller.yml`
- Environment: `release`

No PyPI API token is used. Missing publisher configuration fails the publication job; it must
not be treated as a successful release to all channels. Homebrew dispatch and PyPI publication
are independent, visible downstream jobs and can be retried after GitHub publication.

The WinGet manifests refer to the existing Windows x64 ZIP and its SHA-256 checksum. CI tests
installation, upgrade, command resolution, and removal on Windows using that same ZIP. It
also checks upgrades from a small previous-version fixture so stale files cannot hide a bad
replacement. No additional Windows executable build or signing certificate is required.

The release run keeps the manifests of a stable version for 90 days as the build artifact
`winget-manifests`. After the release is public, submit them to
[winget-pkgs](https://github.com/microsoft/winget-pkgs):

1. In a fork, find the run of the release and download them into the folder for the version:

   ```sh
   gh run list --repo MinorGlitch/ethernity --workflow pyinstaller.yml
   gh run download RUN_ID --repo MinorGlitch/ethernity --name winget-manifests \
     --dir manifests/m/MinorGlitch/Ethernity/X.Y.Z
   ```

2. Open a pull request with only these three files. Its title is
   `New package: MinorGlitch.Ethernity version X.Y.Z` the first time, and
   `Update: MinorGlitch.Ethernity to X.Y.Z` after that.

The repository takes no single-file manifests. Its pull request template names the schema version it
wants; `SCHEMA` in `tooling/release/winget.py` has ours. Community acceptance is a separate step; do
not advertise the WinGet command before acceptance.

The text of the GitHub release starts with the `## Highlights` section of
`docs/releases/X.Y.Z.md`, followed by GitHub's own list of changes. The app reads that section for
its **What's new** panel. Write at most six lines like `- **Name**: What it does`, with up to 15
characters for the name and 47 for the rest; the app leaves out longer ones. Without the section
the app still shows the new version, and **What's new** opens the release page.

Before announcing a stable release, check that GitHub, PyPI, and Homebrew all offer that version,
then update its publication status in the release notes. Keep installation guidance in the README
and wiki consistent with the available channels. WinGet may lag while its submission is reviewed;
document that state. The 1.2 PyPI trusted-publisher setup remains pending; preparing these docs
does not complete it.

## Homebrew release requirements

The [tap](https://github.com/MinorGlitch/homebrew-tap) uses the workflows that `brew tap-new`
generates. This repository only proposes the formula:

1. After a stable `vX.Y.Z` release is published, `pyinstaller.yml` starts `homebrew-tap.yml`. A
   release event created with `GITHUB_TOKEN` does not start other workflows, so this is explicit.
2. `homebrew-tap.yml` generates the formula and opens a pull request in the tap. Running it again
   updates that pull request, or does nothing once the tap has the version.
3. The tap runs `brew test-bot` on the pull request. It builds, installs, and tests bottles for
   Apple silicon macOS and Linux x64.
4. When that passes, run the tap's `brew pr-pull` workflow with the pull request number and head
   commit SHA. It publishes the bottles as a GitHub release, adds them to the formula, and closes
   the pull request. Do not use the merge button, which skips the bottles.

The `homebrew-production` environment is restricted to `master` and `v*` and holds
`HOMEBREW_TAP_TOKEN`. The token needs write access to contents and pull requests in the tap.
`HOMEBREW_TAP_REPO` can name a different tap repository.

The formula generator resolves Python resources from the release's `uv.lock`, including their
SHA-256 checksums. It selects compatible wheels for each platform and uses the locked source
archive when no matching wheel exists or a wheel cannot be relocated by Homebrew.
On macOS, `cbor2` is built from source because its wheels lack space for Homebrew to rewrite
the library path. On Linux, the formula links Pillow's bundled libpng to Homebrew's zlib, because
`brew linkage` rejects the system one. Other compatible wheels remain in use. Selection checks the CPython version and ABI,
architecture, and minimum platform version: macOS 13 or glibc 2.35. These wheel limits do not
extend the operating systems covered by the bottle tests. Bottles are built on macOS 15 and also
install on newer versions.

## CI and packaging rehearsal

Linux, macOS, and Windows each run the unit, integration, rendering, and UI suites in four
concurrent jobs: two balanced UI groups, PDF rendering tests, and unit/integration tests. The
groups do not overlap. Linux collects branch coverage in all four jobs; a separate job combines
the results and enforces the application (85%), terminal app (85%) and document inspector (45%)
gates without rerunning tests. Browser, visual, portability, compatibility, and audit gates remain
separate.
Local runs and CI use `tooling/check_tests.py` for Python test selections and coverage thresholds.
Run `uv run --locked --extra dev python -m tooling.check_tests` before pushing Python changes;
the default includes integration, E2E and terminal visuals as well as the coverage gates.
The responsive PDF matrix and terminal snapshot suite run concurrently. Only rendering jobs
install Poppler, and only core jobs install Node dependencies and download printed-kit references.
The minimum-Python Linux portability check keeps its full selection and uses two pytest workers.

The kit verification job uses the official Playwright container, pinned by version and digest,
with its browsers and system libraries already installed. Keep that image aligned with the
Playwright version in `kit/package-lock.json`. The job still verifies the generated bundle files,
runs the Node tests, and checks both kit variants in Chromium and WebKit. It does not download
browser dependencies through apt or raise the job's 20-minute limit.

`native-packages.yml` builds the same four native archives for CI and releases. On pull requests,
documentation-only changes skip native builds. `homebrew-rehearsal.yml` runs `brew test-bot` on
both Homebrew platforms, as the tap does. Pull requests run it when
packaging, dependency, workflow, script, or packaged-resource files change. Master push, scheduled,
and manual CI runs perform the full packaging rehearsal. None of these CI builds publish files.

The Windows and macOS native jobs also create desktop installers from their existing build.
Lifecycle checks install a `0.0.1` fixture with the current runtime and an obsolete file, upgrade
to the actual installer, reinstall, and uninstall. This tests installer replacement rather than
an older Ethernity release; the format-compatibility suite still tests old backups. Checks launch
the installed browser app and restore the frozen root/update fixture with its bundled CLI.
Windows also checks shortcuts, uninstall registration, unchanged PATH, preserved unrelated files,
and rejection of install/uninstall while the app is running. macOS mounts both DMGs, copies and
replaces the complete app, verifies its ad-hoc signature, and launches through Launch Services.

The Linux native jobs install a small `0.0.1` package in Ubuntu 22.04 and Fedora containers without
network access, upgrade it to the built `.deb` or `.rpm`, restore the frozen root/update fixture,
and remove it. They check that the upgrade deletes obsolete files and that removal deletes the
program and its command. Pre-release versions use a tilde, such as `1.2.0~rc1`, so that apt and rpm sort them
before the final release.

Homebrew installs locked wheels together and keeps the source-build toolchain only on targets
that need source resources. macOS still builds `cbor2` from source for bottle relocation.
`brew test-bot` builds the formula, installs the resulting bottle, and runs the recovery test.

`python-packages.yml` builds the source archive and builds, checks, and installs a wheel from it
for both CI and releases. The Homebrew rehearsal generates its formula from that archive, so it
checks installation before a public release exists and does not wait for native archives or
WinGet. Release signing waits for both Python and native package verification.

Python commands use `UV_LOCKED=true`; setup rejects an outdated `uv.lock`. Source and wheel builds
use the locked build dependencies without a second, unpinned build environment. Kit and packaging
artifacts remain available for 30 days so failed jobs can be retried with the same files.
Workflow syntax is checked with a pinned, checksum-verified actionlint binary.

The native matrix and asset inventory live in `tooling/release/inventory.py`. Shared publication
code validates exact file sets, handles draft retries, and refuses replacements. Its tests exercise
failed uploads, moved tags, draft lookups, prereleases, and completed-release retries.

## Linux binary baseline

Both Linux architectures build and smoke-test on Ubuntu 22.04. The package job checks every bundled
ELF file and rejects requirements newer than glibc 2.35. Ubuntu 22.04 is the tested minimum; this is
not a promise that every distribution with the same glibc version has all required system libraries.
The native smoke test restores a frozen root and update using the packaged executable.
Linux x64, Linux ARM64, and macOS also pipe `install.sh` into a shell with the real built archive:
install, rejection of damaged and invalid replacements, upgrade, reinstall, and uninstall. A failed
replacement restores the previous installation.
Homebrew's separate Apple silicon macOS and Linux x64 jobs install and test their bottles after
building them from source.

## Extension compatibility checks

For releases that include v1.2 extensions, CI must pass these frozen checks:

- `uv run pytest tests/e2e/test_end_to_end_v1_2_extension_golden.py -v`
- `cd kit && node --test tests/v1_2_extension_frozen_e2e.test.mjs`
- `cd kit && node build_kit.mjs`
- `cd kit && node --test tests/loader_html.test.mjs`
- `cd kit && npm run test:browser`

The default `recovery_kit.bundle.html` and `recovery_kit.scanner.bundle.html` files use gzip around
a Roadroller-packed application. Roadroller is a build dependency; opening a kit needs no network.
`kit/lib/pack_kit.mjs` packs the application as JavaScript, which Roadroller compresses better than
HTML: the page's markup and styles travel as a string in the script. It keeps one set of fixed
packing parameters for the lean and scanner variants, with fourteen contexts and a 64 MiB model
budget. The decoder runs in a disposable worker; each build verifies that it reproduces the
complete application before publishing a bundle.
To retune after substantial application changes, run Roadroller's CLI with
`-O2 -M64 -Sx14 -D -t js -a write` on the exact output of `kitScript`. Compare the final
gzip size, printed QR count, memory use, and browser startup time before saving the selected
parameters. Ordinary builds use those saved parameters without an optimizer search.

The generated `recovery_kit.assembler.html` template is also packaged for printing the two startup
codes. All three resources are rebuilt from `kit/`; the assembler template is not a standalone
recovery app.
The build compresses each bundle with the pinned `@gfx/zopfli` npm development dependency at 100
iterations and verifies the decompressed output before publishing it. No separate compressor
executable is needed. The compressor runs only during the build and is not included in the kit.
The kit script targets ES2022. `kit/lib/build_transforms.mjs` removes internal error wording
from the kit and the noble crypto packages. Every check stays, as do the messages that the page can
show. The unit tests run the source, which keeps the full wording for debugging. The build fails if
the removal no longer matches its source.

Python wheels and PyInstaller distributions embed only these two bundles and the assembler template.

Rendered documents are validated with the bundled PDFium library through `pypdfium2`.
PyInstaller distributions must include that native library and both PDFium version files.
Homebrew installs the locked platform wheel so page validation works without a system PDF viewer.

Wheels and PyInstaller distributions must also include `resources/designs/_shared/*.json`.
The built-in A5 layouts use these files together with each design's `design.json` and `style.json`.

Both must also include `resources/themes/*.toml`, the ready-made color themes of the app.

The generated default bundles must support extensions and pass the Chromium and WebKit tests for
local-file loading and recovery worker execution before release. Offline browser recovery kit
bundles are generated during the release build.

The local `scripts/build_pyinstaller.sh` and `scripts/build_pyinstaller.ps1` wrappers run `npm ci`,
generate both default gzip bundles, reject missing or extra packaged HTML bundles, and then run
PyInstaller. They require a Node.js version supported by [kit/package.json](../kit/package.json)
and npm.

`pyproject.toml` owns the packaged bundle inventory. The build backend, local wrappers, CI,
and release jobs share `tooling/release_resources.py` to check that inventory and the minimum
bundle size. The source archive includes this verifier so building from a release uses the same
checks. Run it from the project root:

```sh
python -m tooling.release_resources --kit-directory src/ethernity/resources/kit
python -m tooling.release_resources dist/*.whl dist/*.tar.gz
```

## Verification example

Put your download, `SHA256SUMS` and `SHA256SUMS.sigstore.json` from the same release in one folder.
First check who made the list, with
[cosign](https://docs.sigstore.dev/cosign/system_config/installation/):

```sh
tag=v1.2.0
cosign verify-blob \
  --certificate-identity "https://github.com/MinorGlitch/ethernity/.github/workflows/pyinstaller.yml@refs/tags/${tag}" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com" \
  --bundle SHA256SUMS.sigstore.json \
  SHA256SUMS
```

Then check your download against the list. It must say `OK` after the name of the file:

```sh
sha256sum --ignore-missing --check SHA256SUMS         # Linux
shasum -a 256 --ignore-missing --check SHA256SUMS     # macOS
```

In PowerShell, compare the output of `Get-FileHash FILE` with the line for that file.

For a release created by manually dispatching the workflow from master, use this exact certificate
identity instead:
`https://github.com/MinorGlitch/ethernity/.github/workflows/pyinstaller.yml@refs/heads/master`.
Keep the issuer check in both cases. The signing job verifies the new signature against its own
workflow identity before upload. Releases before 1.2.0 have a signature for each file instead.

Python prereleases such as `v1.2.0rc1`, `v1.3.0b1`, and `v1.3.0.dev1` are always marked as
prereleases. Manual dispatch can also mark a final version as a prerelease. Homebrew publication
accepts only published stable tags of the form `vX.Y.Z`.

## Do not run an unverified download

Do not run the binary yet if any of these are true:

- the archive name does not match your OS and CPU
- `SHA256SUMS` or its signature came from a different release
- the signature or the checksum does not match

## Related

- [Wiki: Release files](https://github.com/MinorGlitch/ethernity/wiki/Release-Artifacts)
- [Format specification](format.md)
- [v1.2 extension publication rules](extension_publication_rules.md)
- [Format rationale and recovery guidance](format_rationale.md)
- [Security policy](../SECURITY.md)
