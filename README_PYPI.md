# Ethernity

**Backups that live on paper.**

Ethernity encrypts your files and turns them into pages of QR codes to print. It splits the key over
separate sheets. The pages plus any two of the three sheets bring the files back. A recovery guide has
the same data as text, to type if a code won't scan.

Use it for the small files you can't afford to lose: seed phrases, password databases, recovery codes,
SSH keys, certificates. It runs on macOS, Windows and Linux, in the terminal or in your browser. It
works offline and needs no account.

See the [project page](https://github.com/MinorGlitch/ethernity) for recordings of the app and pictures
of the printed pages.

## Install

Install it with [uv](https://docs.astral.sh/uv/getting-started/installation/), which also gets Python
for you:

```sh
uv tool install --python 3.13 ethernity-backup
```

If you have Python 3.11 or newer, you can use [pipx](https://pipx.pypa.io/stable/installation/):

```sh
pipx install ethernity-backup
```

The package is `ethernity-backup` and the command is `ethernity`. To update, run
`uv tool upgrade ethernity-backup` or `pipx upgrade ethernity-backup`.

The [installation guide](https://github.com/MinorGlitch/ethernity/blob/master/docs/install.md) covers
the ways to install without Python: a one-line script, Homebrew, Linux packages and desktop apps.

## Make your first backup

1. Run `ethernity` and press `n` for a new backup. Mark files with `space`.
2. Press `r` to review the pages, then create the PDFs.
3. Press `o` to open the PDFs. Print them at 100% size.
4. Press `t`, choose the printed page, and pick a scan of it to test that it reads.
5. Go home with `esc` and press `r`. Open your scans, load two sheets, and restore into a new folder.
6. Store the sheets in different places, away from the backup pages.

Press `?` anywhere for help. To use the same app in your browser, run `ethernity --web`.

## After the first backup

- **Add files** prints an update of a few pages. The sheets you already have open it too.
- **Replace sheets** makes new recovery sheets.
- **Rebuild** combines a backup and its updates into one new backup.
- **Recovery kit** prints a web page that opens your backups offline, without Ethernity.

## How much fits on paper?

A recovery phrase or a short note fits on one page of codes. These counts are for one file that
doesn't compress, in the default design on A4.

| File size | Pages of QR codes | All pages, with the guide and sheets |
| ---: | ---: | ---: |
| 1 KB | 1 | 8 |
| 10 KB | 3 | 18 |
| 100 KB | 23 | 115 |

Text usually compresses well and needs fewer pages. The app shows the count before you print. A
backup holds up to 1 MiB of encrypted data and 2,048 files. The
[capacity page](https://github.com/MinorGlitch/ethernity/wiki/Capacity-and-page-counts) has more
examples.

## Use it from a script

You can run the same tasks as commands.

```sh
# Back up a folder. Add --preview instead of --yes to see the plan and write nothing.
ethernity run backup --input ./documents --output-dir ./paper-backup --yes

# Restore from a folder of scans and two sheets.
ethernity run restore --scan ./scans \
  --recovery-document sheet-1.pdf --recovery-document sheet-3.pdf \
  --output ./restored --yes
```

`ethernity run --help` lists the other commands.

## Security

Ethernity encrypts with [age](https://age-encryption.org/) and splits the key with Shamir secret sharing.
The backup pages don't reveal your files without the passphrase or enough sheets. Signatures show
whether pages and sheets belong together. The
[security page](https://github.com/MinorGlitch/ethernity/blob/master/SECURITY.md) has the full details.

Ethernity 1.2 opens backups made with 1.0 and 1.1. The
[format](https://github.com/MinorGlitch/ethernity/blob/master/docs/format.md) is documented, so anyone
can write a reader for it.

## More

- [1.2 release notes](https://github.com/MinorGlitch/ethernity/blob/master/docs/releases/1.2.0.md)
- [Advanced operations](https://github.com/MinorGlitch/ethernity/blob/master/docs/advanced_operations.md)
- [Compatibility with older backups](https://github.com/MinorGlitch/ethernity/blob/master/docs/format_history.md)
- [Contributing](https://github.com/MinorGlitch/ethernity/blob/master/CONTRIBUTING.md)

Ethernity is free software under the
[GPL, version 3 or later](https://github.com/MinorGlitch/ethernity/blob/master/LICENSE).
