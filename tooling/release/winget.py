"""Write the manifests that the WinGet community repository takes for one release.

It accepts only a set of three files, in a folder with nothing else in it.
"""

from __future__ import annotations

from pathlib import Path

from tooling.release.inventory import WINGET_MANIFESTS, WINGET_PACKAGE, validate_tag
from tooling.release.publish import digest

SCHEMA = "1.28.0"
LOCALE = "en-US"


def manifests(archive: Path, tag: str, url: str) -> dict[str, str]:
    """The text of each file by its name. ``url`` is where WinGet downloads ``archive``."""

    version = validate_tag(tag, tag.removeprefix("v"))
    if version.is_prerelease or version.is_devrelease:
        raise ValueError("WinGet requires a stable release")
    repository = "https://github.com/MinorGlitch/ethernity"
    bodies = (
        ("version", f"DefaultLocale: {LOCALE}\n"),
        (
            "installer",
            f"""\
InstallerType: zip
NestedInstallerType: portable
NestedInstallerFiles:
- RelativeFilePath: ethernity-{tag}-windows-x64/ethernity.exe
  PortableCommandAlias: ethernity
Installers:
- Architecture: x64
  InstallerUrl: {url}
  InstallerSha256: {digest(archive).upper()}
""",
        ),
        (
            "defaultLocale",
            f"""\
PackageLocale: {LOCALE}
Publisher: MinorGlitch
PublisherUrl: https://github.com/MinorGlitch
PublisherSupportUrl: {repository}/issues
PackageName: Ethernity
PackageUrl: {repository}
License: GPL-3.0-or-later
LicenseUrl: {repository}/blob/{tag}/LICENSE
ShortDescription: Create encrypted paper backups and recover files offline.
Moniker: ethernity
Tags:
- backup
- encryption
- paper-backup
- qr-code
- recovery
ReleaseNotesUrl: {repository}/releases/tag/{tag}
""",
        ),
    )
    return {
        name: _manifest(kind, str(version), body)
        for name, (kind, body) in zip(WINGET_MANIFESTS, bodies, strict=True)
    }


def _manifest(kind: str, version: str, body: str) -> str:
    schema = f"https://aka.ms/winget-manifest.{kind}.{SCHEMA}.schema.json"
    return f"""\
# yaml-language-server: $schema={schema}

PackageIdentifier: {WINGET_PACKAGE}
PackageVersion: {version}
{body}ManifestType: {kind}
ManifestVersion: {SCHEMA}
"""
