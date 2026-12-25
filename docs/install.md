# Install Ethernity

The desktop app opens in your browser. The `ethernity` command opens in your terminal by default.
Packaged downloads include Python, PDF fonts, browser assets, and the recovery kits.

## Browser mode

Run `ethernity --web` to open the same app in your default browser. The app runs on your computer,
uses your usual settings, and reads and writes your local files. Fonts and scripts are local too;
an internet connection is not needed. No additional installation is required. The app can
[look for new versions](#new-versions) if you turn that on.

When launched with `ethernity --web`, keep the terminal open; Ctrl+C stops the server and its
sessions. It cancels a running operation, or waits if files are already being saved. On Windows
it always waits for the operation to finish. Pressing Ctrl+C again stops within a few seconds
without waiting for the save, and can leave temporary files behind. Closing a browser tab lets its
operation finish before that session ends.

Desktop launches add an Ethernity icon to the macOS menu bar or Windows notification area.
Its menu shows task progress and the most recent result. Use **Open Ethernity** to reopen the
browser and **Quit Ethernity** to exit. Quit waits for active operations to finish writing files.
Closing the last tab leaves the desktop launcher running; an active operation finishes before
that tab's session closes. Reopening starts a new session. Files already written remain on disk.

The server listens only on `127.0.0.1` and chooses an available port. The terminal command prints
a private link for that launch. Use `ethernity --web --no-open` to open it yourself. It cannot be
used from another computer. The file picker and Open folder actions operate on the computer
running Ethernity.

Browser mode is separate from the standalone HTML recovery kit, which needs no running Ethernity
process and can be kept with a backup.

## Choose a release

These instructions describe Ethernity 1.2. See the [release notes](releases/1.2.0.md) for changes
and publication status. Check the version offered by
[GitHub Releases](https://github.com/MinorGlitch/ethernity/releases), Homebrew, or PyPI before
installing; the channels publish separately. Follow the README at your release tag when its
commands differ from this guide.

The installer commands below require a release containing `install.sh`, `install.ps1`, and
`SHA256SUMS`, introduced in 1.2. A script downloaded from a release installs that release by
default. Download a fresh script when upgrading; do not fetch installers from `master`.

## macOS

### Desktop app

On Apple silicon, download `ethernity-vX.Y.Z-macos-arm64.dmg` from the release, open it, and
drag Ethernity to Applications. Eject the disk image, then open Ethernity from Applications.
It opens your default browser and works without an internet connection.

To update, close Ethernity's browser tabs, wait for it to stop, then drag the new app to
Applications and choose **Replace**. To uninstall, close its tabs and move Ethernity.app to the
Trash. Your settings and backups remain outside the app. The DMG does not install a shell command;
use Homebrew or a portable archive if you also want `ethernity` in a terminal.

The app is not notarized or signed with an Apple Developer ID. macOS may block its first launch.
See [download verification](release_files.md#verification-example) before allowing it in
**System Settings > Privacy & Security**. Do not disable Gatekeeper globally.

### Terminal app

On Apple silicon, with [Homebrew](https://brew.sh/) installed:

```sh
brew install minorglitch/tap/ethernity
ethernity --version
ethernity
```

Update with `brew update`, then `brew upgrade ethernity`. Remove the application with
`brew uninstall ethernity`. These commands keep your backups and application settings.

Without Homebrew, use the `macos-arm64` [portable download](#portable-downloads) for Apple
silicon. Builds are not notarized. See
[download verification](release_files.md#verification-example) before deciding whether to allow
an unsigned executable through macOS security settings. Do not disable Gatekeeper globally.

Starting with 1.2, we no longer build native Intel Mac archives or Homebrew bottles. Intel Mac
users can use the [Python installation route](#python-users); Intel macOS is not tested in CI.

## Windows

Use Windows 10 or newer on x64. There is no native Windows ARM build.

### Desktop app

Download and run `ethernity-vX.Y.Z-windows-x64-setup.exe` from the release, then open Ethernity
from Start. Setup installs for your account without administrator access, under
`%LOCALAPPDATA%\Programs\Ethernity Desktop`. A desktop shortcut is optional.
The app opens your default browser. Windows may warn that the installer has no publisher signature;
[verify the download](release_files.md#verification-example) before running it.

To update, close Ethernity's browser tabs and run the new setup file. Setup keeps the same
Installed Apps entry and removes the previous runtime. To uninstall, remove **Ethernity** from
Windows **Installed apps**. Settings and backups are kept.

The desktop installer does not change PATH. The PowerShell and WinGet routes below provide the
terminal command and can coexist with the desktop app. Update or remove each copy using the
method that installed it.

### Terminal app

Download `install.ps1` from the release you want, open PowerShell in the download directory,
and run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

Open a new terminal, then run:

```powershell
ethernity --version
ethernity
```

The installer puts the complete application in `%LOCALAPPDATA%\Programs\Ethernity\current`
and adds that directory to your user PATH. It does not require administrator access. To update,
download the new release's installer and run the same command. A failed download, checksum,
or executable check leaves the working installation in place.

To remove an installation made by this script:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall
```

Removal also removes its PATH entry. Your settings and backups stay where they are.
If you used `-InstallRoot` when installing, pass the same path when updating or removing it.
The installer can upgrade installations made by the earlier Ethernity PowerShell script.

Stable 1.2 releases include a WinGet manifest for the same Windows ZIP,
but `winget install` will not work until the package is accepted into the WinGet community
repository. Keep using the installer or ZIP until then. After acceptance, install, upgrade,
and remove it through WinGet rather than mixing installation methods.

## Linux

The Linux downloads support x86_64 and ARM64 with glibc 2.35 or newer. Ubuntu 22.04 is the tested
minimum. Alpine and other musl-based distributions cannot use them.

### Deb and rpm packages

Use these on Debian 12, Ubuntu 22.04, and newer versions of either, and on Fedora and openSUSE
Tumbleweed. Download the file for your system and processor from the release:
`ethernity-vX.Y.Z-linux-x64` or `ethernity-vX.Y.Z-linux-arm64`, ending in `.deb` for Debian and
Ubuntu or `.rpm` for Fedora and openSUSE. The packages are not signed, so
[verify the download](release_files.md#verification-example) first.

Then run the command for your system in the download directory. The `./` is needed.

| System | Install or update | Remove |
| --- | --- | --- |
| Debian, Ubuntu | `sudo apt install ./ethernity-v1.2.0-linux-x64.deb` | `sudo apt remove ethernity` |
| Fedora | `sudo dnf install ./ethernity-v1.2.0-linux-x64.rpm` | `sudo dnf remove ethernity` |
| openSUSE | `sudo zypper install --allow-unsigned-rpm ./ethernity-v1.2.0-linux-x64.rpm` | `sudo zypper remove ethernity` |

The package installs the `ethernity` command for all users and includes Python and every library
it needs. It does not add a repository, so your system will not update it by itself. To update,
download the new release's package and run the same command. Settings and backups are kept when
you update or remove it.

If you used `install.sh` before, remove that copy with `sh install.sh --uninstall`. Your terminal
may otherwise keep finding it first.

### Install script

The script works on any supported distribution and needs no root access. Some distributions may
need additional system libraries; the executable check stops an install that cannot run.

Download `install.sh` from the release you want and run:

```sh
sh install.sh
ethernity --version
ethernity
```

The installer needs `curl`, `tar`, and the usual system tools, including `sha256sum`.
It installs under `${XDG_DATA_HOME:-$HOME/.local/share}/ethernity/app` and adds a command link
at `~/.local/bin/ethernity`. If `~/.local/bin` is not on your PATH,
add this line to your shell startup file, then open a new terminal:

```sh
export PATH="$HOME/.local/bin:$PATH"
```

To update, download the new release's installer and run it again. To remove this installation:

```sh
sh install.sh --uninstall
```

The installer leaves settings and backups alone. Custom `--install-root` and `--bin-dir`
paths must also be supplied when updating or removing that installation.

If you already use Homebrew on Linux, `brew install minorglitch/tap/ethernity` remains available.
Use Homebrew's upgrade and uninstall commands for that installation.

## Portable downloads

Use an archive when you do not want an installer or need to move the application to an offline
computer. Download the file matching the operating system and processor of the computer that
will run it. Windows uses `.zip`; Linux and macOS use `.tar.gz`.

1. Download the archive and its `.sigstore.json` file from the same release.
2. [Verify the download](release_files.md#verification-example) before transferring it.
3. Extract the whole archive into a new directory. Keep the executable with all accompanying files.
4. Open a terminal in that directory and run `./ethernity` on macOS/Linux or `.\ethernity.exe`
   in PowerShell.

To update a portable copy, extract the new version into a separate directory and try it before
removing the old directory. To uninstall, delete only the extracted application directory.
Store backups outside that directory. Portable copies do not add a command to PATH.

The 1.2 installers also accept local downloads. For example, on Linux:

```sh
sh install.sh --version 1.2.0 \
  --archive ./ethernity-v1.2.0-linux-x64.tar.gz --checksums ./SHA256SUMS
```

The PowerShell equivalents are `-Version`, `-Archive`, and `-Checksums`. Download the script,
archive, and checksum file from the same release, and verify signatures before going offline.

## Download checks

The shell and PowerShell installers require a matching SHA-256 checksum from the release's `SHA256SUMS`.
A missing or mismatched checksum stops installation. The checksum detects changed or damaged
downloads; a checksum downloaded alongside an archive is not independent proof of its publisher.

For publisher verification, install [cosign](https://docs.sigstore.dev/cosign/system_config/installation/)
and pass `--verify-signature` on Linux or `-VerifySignature` on Windows. This checks the archive's
Sigstore bundle against Ethernity's release workflow and GitHub's identity provider. Missing
cosign or a failed signature stops installation. There is no automatic verification bypass.
This option downloads the bundle and requires an internet connection.

## Python users

With [uv](https://docs.astral.sh/uv/getting-started/installation/) installed:

```sh
uv tool install --python 3.13 ethernity-backup
ethernity
```

uv installs a suitable Python if needed and isolates Ethernity's dependencies. If the command is
not found, run `uv tool update-shell` and open a new terminal. Update with
`uv tool upgrade ethernity-backup`; uninstall with `uv tool uninstall ethernity-backup`.

If you already have Python 3.11 or newer and [pipx](https://pipx.pypa.io/stable/installation/):

```sh
pipx install ethernity-backup
```

Use `pipx upgrade ethernity-backup` to update and `pipx uninstall ethernity-backup` to remove it.
The package name is `ethernity-backup`; the installed command is `ethernity`.

## New versions

The first time you open the app, it asks if it may look for new versions once a day. Until you
say yes, it does not go online. When a new version is out, a panel shows what is new and the
command that updates your copy, or a button that opens the download page. The app never downloads
or installs anything itself. **Skip this version** hides the panel until the version after it.

Looking for a new version asks GitHub for the latest release and sends nothing about your backups
or files. As with any web page, GitHub sees your IP address. Without a connection, the app works
as usual.

You can change your answer under **Settings**, in the row **New versions**, or in the settings
file:

```toml
[updates]
check = true
```

Settings files from older versions get this option, turned off, the next time the app opens. With
the environment variable `ETHERNITY_NO_UPDATE_CHECK=1` the app neither asks nor looks, whatever the
settings say. `ethernity run` commands never look for new versions.

## The first start

The first time the app opens, it asks three things: your paper size, a design for the pages, and how
many recovery sheets to make. You can skip it, and change the answers later under **Settings**. It
stays away if you already changed any setting. The environment variable `ETHERNITY_NO_SETUP=1` turns
it off.

## After installing or upgrading

Run `ethernity --version` to check which copy your terminal finds. If it is the wrong one,
use `command -v ethernity` on macOS/Linux or `Get-Command ethernity -All` in PowerShell. Remove
the old installation using the method that installed it.

Start `ethernity` in a terminal window of at least 116 by 34 characters, create a backup of a
disposable file, and test restoring it. After an upgrade,
also restore an existing backup into a new destination. Updating the application does not require
reprinting a compatible backup.
