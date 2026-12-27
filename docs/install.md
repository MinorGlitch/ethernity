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

## Install script

On macOS and Linux, run:

```sh
curl -fsSL https://raw.githubusercontent.com/MinorGlitch/ethernity/master/install.sh | sh
ethernity
```

Without `curl`, replace `curl -fsSL` with `wget -qO-`. You can also
[read the script](https://github.com/MinorGlitch/ethernity/blob/master/install.sh) first, or
download it and run `sh install.sh`.

The script installs the latest release for your account, without administrator access. It checks the
download against the release's `SHA256SUMS` and starts it once before replacing an older copy. If
anything fails, the older copy stays. The app goes under
`${XDG_DATA_HOME:-$HOME/.local/share}/ethernity/app` and the command is `~/.local/bin/ethernity`. If
your terminal doesn't look in `~/.local/bin`, the script prints the line that adds it.

| To | Run |
| --- | --- |
| Update | The same command again |
| Remove | `curl -fsSL https://raw.githubusercontent.com/MinorGlitch/ethernity/master/install.sh \| sh -s -- --uninstall` |
| Install one version | `curl -fsSL https://raw.githubusercontent.com/MinorGlitch/ethernity/master/install.sh \| sh -s -- --version 1.2.0` |

Updating and removing keep your settings and backups. `--help` lists the other options. With
`--install-root` or `--bin-dir`, use the same paths again to update or remove that copy.

The ready-made app runs on Apple silicon Macs, and on Linux x86_64 and ARM64 with glibc 2.35 or
newer, such as Ubuntu 22.04 and Debian 12. On Intel Macs, Alpine and older Linux systems the script
uses [uv](https://docs.astral.sh/uv/getting-started/installation/) or pipx instead, if you have one
of them. Alpine also needs a compiler, so run `apk add uv build-base` first. Remove that kind of
copy with [uv or pipx](#python-users).

The script installs 1.2.0 and newer. Each release also has its own copy of `install.sh`, which
installs that release and has a signature.

## macOS

### Desktop app

On Apple silicon, download `ethernity-vX.Y.Z-macos-arm64.dmg` from the release, open it, and
drag Ethernity to Applications. Eject the disk image, then open Ethernity from Applications.
It opens your default browser and works without an internet connection.

To update, close Ethernity's browser tabs, wait for it to stop, then drag the new app to
Applications and choose **Replace**. To uninstall, close its tabs and move Ethernity.app to the
Trash. Your settings and backups remain outside the app. The DMG does not install a shell command;
use the install script or Homebrew if you also want `ethernity` in a terminal.

The app is not notarized or signed with an Apple Developer ID. macOS may block its first launch.
See [download verification](release_files.md#verification-example) before allowing it in
**System Settings > Privacy & Security**. Do not disable Gatekeeper globally.

### Terminal app

Use the [install script](#install-script), or on Apple silicon with [Homebrew](https://brew.sh/):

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

The desktop installer does not change PATH and adds no terminal command.

### Terminal app

Use the Windows ZIP from [portable downloads](#portable-downloads), or `uv` or `pipx` as described
under [Python users](#python-users).

If you installed an earlier version with its PowerShell script, delete
`%LOCALAPPDATA%\Programs\Ethernity` and remove `%LOCALAPPDATA%\Programs\Ethernity\current` from your
user PATH. Your settings and backups are kept elsewhere.

Stable 1.2 releases include WinGet manifests for the same Windows ZIP,
but `winget install` will not work until the package is accepted into the WinGet community
repository. Use the ZIP until then. After acceptance, install, upgrade,
and remove it through WinGet rather than mixing installation methods.

## Linux

The Linux downloads support x86_64 and ARM64 with glibc 2.35 or newer. Ubuntu 22.04 is the tested
minimum. Alpine and other musl-based distributions cannot use them; the
[install script](#install-script) uses uv or pipx there. The script works on any distribution and
is the simplest way to install.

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

If you used the [install script](#install-script) before, remove that copy. Your terminal may
otherwise keep finding it first.

### Homebrew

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

The install script also takes a local download:

```sh
sh install.sh --version 1.2.0 \
  --archive ./ethernity-v1.2.0-linux-x64.tar.gz --checksums ./SHA256SUMS
```

Download the script, archive, and checksum file from the same release, and verify signatures before
going offline.

## Download checks

The install script requires a matching SHA-256 checksum from the release's `SHA256SUMS`.
A missing or mismatched checksum stops installation. The checksum detects changed or damaged
downloads; a checksum downloaded alongside an archive is not independent proof of its publisher.

For publisher verification, install [cosign](https://docs.sigstore.dev/cosign/system_config/installation/)
and pass `--verify-signature`. This checks the archive's Sigstore bundle against Ethernity's release
workflow and GitHub's identity provider. Missing cosign or a failed signature stops installation.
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

## Theme and background

The app has five other color themes, one that takes the colors of your terminal, and room for your
own. Choose one under **Settings**, in the row **Theme**. The row **Background** can let the
background of your terminal show behind the app. In the settings file they are:

```toml
[ui]
theme = "ethernity"
see_through = false
```

Settings files from older versions get both options, with the usual look, the next time the app
opens. See [themes](themes.md) for the names and for making your own.

## After installing or upgrading

Run `ethernity --version` to check which copy your terminal finds. If it is the wrong one,
use `command -v ethernity` on macOS/Linux or `Get-Command ethernity -All` in PowerShell. Remove
the old installation using the method that installed it.

Start `ethernity` in a terminal window of at least 116 by 34 characters, create a backup of a
disposable file, and test restoring it. After an upgrade,
also restore an existing backup into a new destination. Updating the application does not require
reprinting a compatible backup.
