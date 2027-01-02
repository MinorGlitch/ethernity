#!/bin/sh
# Copyright (C) 2026 Alex Stoyanov. GPL-3.0-or-later.
#
# Install or update Ethernity on macOS and Linux. No Python or administrator access is needed.
# Where the ready-made app does not run (Intel Macs, Alpine, older Linux), it uses uv or pipx.
#
#   curl -fsSL https://raw.githubusercontent.com/MinorGlitch/ethernity/master/install.sh | sh
#
# Options go after "sh -s --", for example: ... | sh -s -- --uninstall
#
# Everything is in functions, and the last line starts them. A download that was cut short
# does nothing.
set -eu

version=''
repo='https://github.com/MinorGlitch/ethernity'

say() { printf '%s\n' "$*"; }
fail() { printf '%s\n' "Error: $*" >&2; exit 1; }
has() { command -v "$1" >/dev/null 2>&1; }

usage() {
    cat <<'HELP'
Install or update Ethernity for the current user.

  --version VERSION     Install this release instead of the latest one
  --uninstall           Remove Ethernity. Settings and backups are kept
  --verify-signature    Also check who published the release. Needs cosign
  --install-root PATH   Where the app goes (~/.local/share/ethernity/app)
  --bin-dir PATH        Where the ethernity command goes (~/.local/bin)
  --archive FILE        Install a downloaded archive, without a connection
  --checksums FILE      The SHA256SUMS of the same release, for --archive
  --help                Show this help
HELP
}

read_options() {
    [ -n "${HOME:-}" ] || fail 'HOME is not set'
    case "${XDG_DATA_HOME:-}" in
        /*) root=$XDG_DATA_HOME/ethernity/app ;;
        *) root=$HOME/.local/share/ethernity/app ;;
    esac
    bin_dir=$HOME/.local/bin
    archive='' checksums='' verify_signature=false uninstall=false
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --version|--install-root|--bin-dir|--archive|--checksums)
                [ "$#" -ge 2 ] && [ -n "$2" ] || fail "Missing value for $1"
                case "$1" in
                    --version) version=$2 ;;
                    --install-root) root=$2 ;;
                    --bin-dir) bin_dir=$2 ;;
                    --archive) archive=$2 ;;
                    --checksums) checksums=$2 ;;
                esac
                shift 2 ;;
            --verify-signature) verify_signature=true; shift ;;
            --uninstall) uninstall=true; shift ;;
            --help|-h) usage; exit 0 ;;
            *) fail "Unknown option: $1" ;;
        esac
    done
    version=${version#v}
    if [ -n "$archive$checksums" ]; then
        [ -f "$archive" ] && [ -f "$checksums" ] || fail 'Supply both --archive and --checksums'
        [ -n "$version" ] || fail '--archive also needs --version'
        ! "$verify_signature" || fail '--verify-signature needs a download, not --archive'
    fi
    if [ -n "$version" ]; then
        say "$version" | grep -Eq '^[0-9][0-9A-Za-z._-]*$' || fail 'Use a version such as 1.2.0'
    fi
}

# Only a directory that this script made is ever replaced or removed.
check_paths() {
    case "$root$bin_dir" in *'
'*) fail 'Paths must not contain newlines' ;; esac
    case "$root" in /*) ;; *) fail '--install-root must be absolute' ;; esac
    case "$bin_dir" in /*) ;; *) fail '--bin-dir must be absolute' ;; esac
    [ "$root" != / ] && [ "$root" != "$HOME" ] || fail 'Choose a directory only for Ethernity'
    [ ! -L "$root" ] && [ ! -L "$root/current" ] || fail "Must not be a symbolic link: $root"
    if [ -e "$root" ]; then
        [ -f "$root/.ethernity-install" ] || fail "Not made by this script: $root"
        [ "$(cat "$root/.ethernity-install")" = ethernity-installer-v1 ] ||
            fail "Made by a newer version of this script: $root"
    fi
    command_path=$bin_dir/ethernity
    if [ -e "$command_path" ] || [ -L "$command_path" ]; then
        owns_command || fail "$command_path is from another installation. Remove that one first$(how)"
    fi
}

how() {
    case "$(readlink "$command_path")" in
        */uv/tools/*) printf ': uv tool uninstall ethernity-backup' ;;
        */pipx/*) printf ': pipx uninstall ethernity-backup' ;;
    esac
}

owns_command() {
    [ -L "$command_path" ] && [ "$(readlink "$command_path")" = "$root/current/ethernity" ]
}

find_platform() {
    system=$(uname -s) machine=$(uname -m) no_app=''
    case "$system" in
        Linux) target=linux ;;
        Darwin)
            target=macos
            # A terminal that runs under Rosetta says x86_64 on Apple silicon too.
            [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" != 1 ] || machine=arm64 ;;
        *) fail "This script is for macOS and Linux. For other systems see $repo#install" ;;
    esac
    case "$target-$machine" in
        *-arm64|*-aarch64) arch=arm64 ;;
        linux-x86_64|linux-amd64) arch=x64 ;;
        macos-*) no_app='There is no ready-made app for Intel Macs.' ;;
        *) no_app="There is no ready-made app for $machine computers." ;;
    esac
    if [ "$target" = linux ] && [ -z "$no_app" ]; then
        # Prints "glibc 2.35". Alpine and others with musl print nothing.
        glibc=$(getconf GNU_LIBC_VERSION 2>/dev/null) || glibc=''
        major=${glibc#glibc } minor=${glibc#*.}
        case "${major%%.*}-${minor%%.*}" in
            2-3[5-9]|2-[4-9][0-9]) ;;
            *) no_app='The ready-made app needs a Linux with glibc 2.35 or newer.' ;;
        esac
    fi
}

# The same app as a Python package. pip builds what has no ready-made file for this computer.
install_with_python() {
    [ -z "$archive" ] && ! "$verify_signature" ||
        fail "$no_app --archive and --verify-signature do not work here."
    if ! has uv && ! has pipx; then
        fail "$no_app Install uv from https://docs.astral.sh/uv/ and run this again."
    fi
    package=ethernity-backup${version:+==$version}
    if has uv; then
        say "$no_app Installing it with uv instead."
        uv tool install --upgrade --python 3.13 "$package" </dev/null
    else
        say "$no_app Installing it with pipx instead."
        pipx install --force "$package" </dev/null
    fi || fail 'That did not work. A C++ compiler may be missing; on Alpine: apk add build-base'
    say 'To start it, run: ethernity'
}

check_system() {
    missing=''
    for tool in awk grep gzip mktemp tar; do
        has "$tool" || missing="$missing $tool"
    done
    has sha256sum || has shasum || missing="$missing sha256sum"
    [ -n "$archive" ] || has curl || has wget || missing="$missing curl"
    ! "$verify_signature" || has cosign || missing="$missing cosign"
    [ -z "$missing" ] || fail "Install these tools first, then retry:$missing"
}

download() {
    if has curl; then
        quiet=--silent
        if [ "${3:-}" = progress ] && [ -t 2 ]; then quiet=--progress-bar; fi
        curl --fail --location "$quiet" --show-error --proto '=https' --proto-redir '=https' \
            --output "$2" "$1"
    else
        wget -q -O "$2" "$1"
    fi
}

digest() {
    if has sha256sum; then sha256sum "$1"; else shasum -a 256 "$1"; fi | awk '{ print $1 }'
}

begin() {
    stage='' previous=false replaced=false committed=false created=false
    if ! "$uninstall" && [ ! -e "$root" ]; then
        mkdir -p "$root"
        created=true
        say ethernity-installer-v1 > "$root/.ethernity-install"
    fi
    mkdir "$root/.install-lock" 2>/dev/null ||
        fail "Another installer is running. If it was interrupted, remove $root/.install-lock"
    trap finish EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
}

# Runs at the end, also after a failure or Ctrl+C. Puts the old copy back if the new one is not in.
finish() {
    if ! "$committed"; then
        if "$replaced"; then rm -rf "$root/current"; fi
        if "$previous" && [ -d "$stage/previous" ]; then mv "$stage/previous" "$root/current"; fi
        if "$created"; then rm -f "$root/.ethernity-install"; fi
    fi
    [ -z "$stage" ] || rm -rf "$stage"
    rmdir "$root/.install-lock" 2>/dev/null || :
    # Only removes it when it is empty.
    rmdir "$root" 2>/dev/null || :
}

# The names in SHA256SUMS say which version is the latest.
fetch() {
    stage=$(mktemp -d "$root/.stage.XXXXXXXX")
    if [ -n "$archive" ]; then
        cp "$checksums" "$stage/SHA256SUMS"
    else
        from=$repo/releases/latest/download
        [ -z "$version" ] || from=$repo/releases/download/v$version
        download "$from/SHA256SUMS" "$stage/SHA256SUMS" ||
            fail "Could not get ${version:-the latest release}. This script installs 1.2.0 and newer. See $repo/releases"
    fi
    if [ -z "$version" ]; then
        version=$(awk -v end="-$target-$arch.tar.gz" '
            index($2, "ethernity-v") == 1 && substr($2, length($2) - length(end) + 1) == end {
                print substr($2, 12, length($2) - 11 - length(end))
            }' "$stage/SHA256SUMS")
        say "$version" | grep -Eq '^[0-9][0-9A-Za-z._-]*$' ||
            fail "The latest release has no download for $target-$arch. See $repo/releases"
    fi
    release=ethernity-v$version-$target-$arch
    package=$stage/$release.tar.gz
    if [ -n "$archive" ]; then
        cp "$archive" "$package"
    else
        say "Downloading Ethernity $version"
        download "$repo/releases/download/v$version/$release.tar.gz" "$package" progress ||
            fail "Could not download $release.tar.gz"
    fi
}

verify() {
    expected=$(awk -v name="$release.tar.gz" '
        $2 == name { print $1; count++ } END { exit count != 1 }' "$stage/SHA256SUMS") ||
        fail "SHA256SUMS does not list $release.tar.gz once"
    [ -n "$expected" ] && [ "$(digest "$package")" = "$expected" ] ||
        fail 'The download is damaged: its checksum does not match'
    # The signature is on the list of checksums, which now stands for the package.
    if "$verify_signature"; then
        download "$repo/releases/download/v$version/SHA256SUMS.sigstore.json" \
            "$stage/bundle.json" || fail 'Could not download the signature'
        tag=$(say "$version" | sed 's/\./\\./g')
        workflow="$repo/\\.github/workflows/pyinstaller\\.yml"
        cosign verify-blob --bundle "$stage/bundle.json" \
            --certificate-identity-regexp "^$workflow@refs/(tags/v$tag|heads/master)\$" \
            --certificate-oidc-issuer https://token.actions.githubusercontent.com \
            "$stage/SHA256SUMS" || fail 'The signature is not good'
    fi
}

# Nothing may land outside the release directory. The app has links to its own libraries, so
# relative links are fine when they don't go up.
unpack() {
    tar -tzf "$package" > "$stage/names" || fail 'The archive cannot be read'
    awk -v root="$release" '
        $0 != root && index($0, root "/") != 1 { exit 1 }
        /(^|\/)\.\.(\/|$)/ { exit 1 }' "$stage/names" || fail 'The archive has unsafe paths'
    tar -tvzf "$package" > "$stage/members"
    awk '
        substr($0, 1, 1) == "l" {
            split($0, parts, " -> "); link = parts[2]
            if (link == "" || link ~ /^\// || link ~ /(^|\/)\.\.(\/|$)/) exit 1
            next
        }
        substr($0, 1, 1) != "-" && substr($0, 1, 1) != "d" { exit 1 }' "$stage/members" ||
        fail 'The archive has unsafe links or special files'
    mkdir "$stage/extract"
    tar -xzf "$package" --no-same-owner -C "$stage/extract"
    new=$stage/extract/$release
    [ -x "$new/ethernity" ] || fail 'The archive has no ethernity command'
    actual=$("$new/ethernity" --version </dev/null) ||
        fail 'The new version does not run on this computer. Nothing was changed.'
    [ "$actual" = "ethernity $version" ] || fail "Expected version $version, but got: $actual"
    say "v$version" > "$new/.installed-version"
}

# Both moves stay on one file system.
replace() {
    mkdir -p "$bin_dir"
    if [ -d "$root/current" ]; then
        previous=true
        mv "$root/current" "$stage/previous"
    fi
    replaced=true
    mv "$new" "$root/current"
    ln -sf "$root/current/ethernity" "$command_path"
    committed=true
}

explain() {
    say "Installed Ethernity $version"
    found=$(command -v ethernity 2>/dev/null) || found=''
    if [ "$found" = "$command_path" ]; then
        say 'To start it, run: ethernity'
        return
    fi
    if [ -n "$found" ]; then
        say "Your terminal finds another copy first: $found"
        say "Remove that one, or run: $command_path"
        return
    fi
    shell=${SHELL:-}
    shown=$bin_dir
    case "$bin_dir" in "$HOME"/*) shown="\$HOME${bin_dir#"$HOME"}" ;; esac
    # shellcheck disable=SC2088 # The user's shell expands the tilde.
    case "${shell##*/}" in
        zsh) file='~/.zshrc' ;;
        bash) if [ "$target" = macos ]; then file='~/.bash_profile'; else file='~/.bashrc'; fi ;;
        *) file='~/.profile' ;;
    esac
    say ''
    say 'Your terminal does not find it yet. Run this once, then open a new terminal:'
    if [ "${shell##*/}" = fish ]; then
        say "  fish_add_path \"$shown\""
    else
        say "  echo 'export PATH=\"$shown:\$PATH\"' >> $file"
    fi
    say ''
    say 'Then start it with: ethernity'
}

remove() {
    if [ ! -d "$root" ]; then
        say 'Ethernity is not installed here.'
        return
    fi
    begin
    if owns_command; then rm "$command_path"; fi
    rm -rf "$root/current"
    rm -f "$root/.ethernity-install"
    committed=true
    say 'Removed Ethernity. Settings and backups were kept.'
}

main() {
    read_options "$@"
    if ! "$uninstall"; then
        find_platform
        if [ -n "$no_app" ]; then
            install_with_python
            return
        fi
    fi
    check_paths
    if "$uninstall"; then
        remove
        return
    fi
    check_system
    begin
    fetch
    verify
    unpack
    replace
    explain
}

{ main "$@"; }
