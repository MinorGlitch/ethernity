<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="images/readme/logo-dark.png">
    <img src="images/readme/logo-light.png" alt="Ethernity's pixel-art infinity logo, with squares streaming off its open side" width="324" height="138">
  </picture>
</p>

<h1 align="center">Ethernity</h1>

<p align="center"><strong>Backups that live on paper.</strong></p>

<p align="center">
  Ethernity encrypts your files and turns them into pages of QR codes to print.<br>
  It splits the key over separate sheets. The pages plus any two of the three sheets bring the files back.
</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#make-your-first-backup">First backup</a> ·
  <a href="#how-much-fits-on-paper">How much fits</a> ·
  <a href="#compared-with-paperage-and-paperback">Alternatives</a> ·
  <a href="SECURITY.md">Security</a>
</p>

<p align="center">
  <a href="https://github.com/MinorGlitch/ethernity/releases"><img src="https://img.shields.io/github/v/release/MinorGlitch/ethernity" alt="Latest release"></a>
  <a href="https://github.com/MinorGlitch/ethernity/actions/workflows/ci.yml"><img src="https://github.com/MinorGlitch/ethernity/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/MinorGlitch/ethernity" alt="License"></a>
</p>

<p align="center">
  <img src="images/readme/backup_flow.gif" alt="Choosing files and a page design, creating the PDFs, and testing that they open the backup" width="900">
</p>

<p align="center"><sub>The real app with demo files. Waits are shortened. <a href="images/readme/terminal_app_preview.png">Still picture</a></sub></p>

Use it for the small files you can't afford to lose: seed phrases, password databases, recovery codes,
SSH keys, certificates. It runs on macOS, Windows and Linux, in the terminal or in your browser. It
works offline and needs no account. It can look for new versions once a day, if you turn that on.

## What you print

<table>
  <tr>
    <td width="33%"><a href="images/readme/page_backup.png"><img src="images/readme/page_backup.png" alt="A backup page with numbered QR codes"></a></td>
    <td width="33%"><a href="images/readme/page_guide.png"><img src="images/readme/page_guide.png" alt="A recovery guide page with numbered lines of text"></a></td>
    <td width="33%"><a href="images/readme/page_sheet.png"><img src="images/readme/page_sheet.png" alt="Recovery sheet 1 of 3 with one QR code"></a></td>
  </tr>
  <tr>
    <td valign="top"><strong>Backup pages</strong><br>Your files, encrypted, as QR codes.</td>
    <td valign="top"><strong>Recovery guide</strong><br>The same data as text, to type if a code won't scan.</td>
    <td valign="top"><strong>Recovery sheets</strong><br>Each one is a part of the key. One sheet alone opens nothing.</td>
  </tr>
</table>

Three sheets with any two needed is the default. You can choose other numbers, or skip the sheets
and keep the passphrase yourself.

<details>
<summary>The five page designs: Archive, Forge, Ledger, Maritime and Sentinel</summary>
<br>
<table>
  <tr>
    <td><img src="images/readme/design_archive.png" alt="A backup page in the Archive design"></td>
    <td><img src="images/readme/design_forge.png" alt="A backup page in the Forge design"></td>
    <td><img src="images/readme/design_ledger.png" alt="A backup page in the Ledger design"></td>
    <td><img src="images/readme/design_maritime.png" alt="A backup page in the Maritime design"></td>
    <td><img src="images/readme/design_sentinel.png" alt="A backup page in the Sentinel design"></td>
  </tr>
  <tr>
    <td align="center">Archive</td>
    <td align="center">Forge</td>
    <td align="center">Ledger</td>
    <td align="center">Maritime</td>
    <td align="center">Sentinel</td>
  </tr>
</table>

All five print on A4, A5 and Letter paper.
</details>

## Lose a sheet and still get your files back

Open scans or PDFs of the backup pages, then load any two sheets. Here sheet 2 is missing. The wait
while it unlocks is shortened.

<p align="center">
  <img src="images/readme/restore.gif" alt="Opening the backup pages, loading sheets 1 and 3, and restoring four files" width="900">
</p>

## Add files without printing everything again

Changed a password file? Print an update of a few pages and put it with the old ones. The sheets you
already have open it too.

<p align="center">
  <img src="images/readme/add_files.png" alt="Adding two files to an existing backup, which prints three new pages" width="900">
</p>

To restore, keep the original backup and the newest update. Rebuild combines them into one new backup
when you want a single set of pages.

## Restore without Ethernity

The recovery kit is a web page that opens your backups offline, in any modern browser. You can print the kit
itself on five A4 pages. Scan those pages later to get the web page back, even if this app is gone.

<p align="center">
  <img src="images/readme/recovery_kit.png" alt="The recovery kit in a browser, showing four recovered files ready to download" width="760">
</p>

## Match your terminal

Press `,` for Settings and choose a theme: Catppuccin, Catppuccin Latte, Gruvbox, Nord or Tokyo
Night.

<p align="center">
  <img src="images/readme/themes.gif" alt="The home screen in the usual look, the five themes, and a theme file with the see-through background" width="900">
</p>

- **Like this terminal** uses your terminal's colors, including ones set by pywal.
- **See-through** lets your wallpaper show behind the app, if your terminal is transparent.
- **Your own theme** is a file in the `themes` folder next to your settings, such as
  `~/.config/ethernity/themes/rose-pine.toml`. The `colors.toml` of an Omarchy theme works as it is.

```toml
background = "#191724"
foreground = "#e0def4"
accent = "#c4a7e7"
```

You can also set `red`, `orange`, `green`, `cyan`, `blue` and `magenta`. [Themes](docs/themes.md)
has the rest, with files for matugen, pywal and wallust.

## Install

> [!NOTE]
> This page describes version 1.2, which is not released yet. Until it is on
> [GitHub Releases](https://github.com/MinorGlitch/ethernity/releases), the install script stops with
> an error, and Homebrew and PyPI install an older version that looks different.

On macOS or Linux, run:

```sh
curl -fsSL https://raw.githubusercontent.com/MinorGlitch/ethernity/master/install.sh | sh
```

It needs no administrator access, and running it again updates Ethernity. Or choose another way:

| System | How to install |
| --- | --- |
| macOS or Linux, with Homebrew | `brew install minorglitch/tap/ethernity` |
| Windows, x64 | Download and run `-setup.exe` from the release |
| Debian, Ubuntu, Fedora, openSUSE | Download the `.deb` or `.rpm` from the release and [install it](docs/install.md#deb-and-rpm-packages) |
| Any, with Python 3.11 or newer | `uv tool install --python 3.13 ethernity-backup` or `pipx install ethernity-backup` |

Then run `ethernity` in a terminal of at least 116 by 34 characters. On Windows, open Ethernity from
Start. To use the same app in your browser, run `ethernity --web`. It stays on your computer.

The [installation guide](docs/install.md) covers what the script does, the macOS desktop app, the
Windows terminal version, updates, removal and older systems. The desktop apps are not signed by
Apple or Microsoft, so your system may warn you. The guide shows how to verify a download first.

## Make your first backup

Try it with a file that doesn't matter.

1. Run `ethernity` and press `n` for a new backup. Mark files with `space`.
2. Press `r` to review the pages, then create the PDFs.
3. Press `o` to open the PDFs. Print them at 100% size. With "fit to page", codes may not scan.
4. Press `t`, choose the printed page, and pick a scan of it to test that it reads.
5. Go home with `esc` and press `r`. Open your scans, load two sheets, and restore into a new folder.
6. Keep the sheets in different places, away from the backup pages.

Press `?` anywhere for help. Paper is an extra copy, so keep another backup of files that matter.

## How much fits on paper?

A recovery phrase or a short note fits on one page of codes. Photos and archives quickly need too many
pages. These counts are for one file that doesn't compress, in the default design on A4.

| File size | Pages of QR codes | All pages, with the guide and sheets |
| ---: | ---: | ---: |
| 1 KB | 1 | 8 |
| 10 KB | 3 | 19 |
| 100 KB | 23 | 121 |

Text usually compresses well and needs fewer. The app shows the count before you print. A backup holds
up to 1 MiB of encrypted data and 2,048 files. The
[capacity page](https://github.com/MinorGlitch/ethernity/wiki/Capacity-and-page-counts) has more examples.

## Use it from a script

The same tasks are also commands.

```sh
# Back up a folder. Add --preview instead of --yes to see the plan and write nothing.
ethernity run backup --input ./documents --output-dir ./paper-backup --yes

# Restore from a folder of scans and two sheets.
ethernity run restore --scan ./scans \
  --recovery-document sheet-1.pdf --recovery-document sheet-3.pdf \
  --output ./restored --yes
```

`ethernity run --help` lists the other commands. [Advanced operations](docs/advanced_operations.md)
explains updates, older versions and replacement sheets.

## Compared with PaperAge and Paperback

[PaperAge](https://github.com/matiaskorhonen/paper-age) and
[Paperback](https://github.com/cyphar/paperback) are good tools for the same worry.

| | Ethernity | PaperAge | Paperback |
| --- | --- | --- | --- |
| Backs up | Files and folders, up to 1 MiB encrypted | One input, up to about 1.9 KiB | One input |
| Opens with | A passphrase, or some of the sheets | A passphrase | Some of the sheets |
| Reads the paper | From scans, PDFs or typed text | With any QR scanner and any age tool | From codes you scan yourself and paste in |
| Later changes | Prints an update | Print a new page | Print a new backup |
| Used through | Terminal app, browser or commands | Commands, or a web app | Commands |

Choose PaperAge for one short secret and a passphrase you will remember. It is simpler, and it doesn't
need PaperAge to restore. Choose Ethernity for several files, for a key shared between people or places,
or for a backup that changes.

## Security

Ethernity encrypts with [age](https://age-encryption.org/) and splits the key with Shamir secret sharing.
Signatures show whether pages and sheets belong together. The
[security page](SECURITY.md) says what this protects against and what it doesn't. It makes no claim of an
independent security audit.

- Anyone with the backup pages and enough sheets can open the backup. Store them apart.
- New sheets don't cancel old ones. If someone has your sheets, make a new backup and destroy the old pages.
- Make and restore backups on a computer you trust.

Ethernity 1.2 still opens backups made with 1.0 and 1.1. The [format](docs/format.md) is documented, so
others can write a reader for it.

## More

- [Installation guide](docs/install.md)
- [Advanced operations](docs/advanced_operations.md)
- [Format specification](docs/format.md), its [rationale](docs/format_rationale.md) and
  [compatibility with older backups](docs/format_history.md)
- [Contributing](CONTRIBUTING.md)

Ethernity is free software under the [GPL, version 3 or later](LICENSE). Paperback inspired it.
[Rememory](https://github.com/eljojo/rememory) takes a related approach, and Ethernity uses none of its
code or assets.
