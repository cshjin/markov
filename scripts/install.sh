#!/bin/sh
# MarkovStudio one-line native installer for Linux x64 and macOS x64 (zero-ZIP).

set -eu

REPO="${MARKOV_INSTALL_REPO:-cshjin/markov}"
VERSION="${MARKOV_INSTALL_VERSION:-latest}"
METHOD="${MARKOV_INSTALL_METHOD:-native}"
INSTALL_DIR="${MARKOV_INSTALL_DIR:-}"
BIN_DIR="${MARKOV_BIN_DIR:-$HOME/.local/bin}"
BASE_URL="${MARKOV_INSTALL_BASE_URL:-}"
DRY_RUN=0

usage() {
  cat <<'EOF'
MarkovStudio one-line native installer for Linux x64 and macOS x64 (zero-ZIP).

Usage:
  curl -fsSL https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.sh | sh
  curl -fsSL https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.sh | sh -s -- --version v0.2.0a5

Options:
  --version <tag>            Release version/tag (default: latest release)
  --repo <owner/name>        GitHub repository (default: cshjin/markov)
  --method <native|appimage> Linux install format: unpacked .tar.zst (default) or single-file .AppImage
  --install-dir <dir>        Target application directory (Linux native or macOS .app parent)
  --bin-dir <dir>            Directory for the `markovstudio` command symlink (default: $HOME/.local/bin)
  --base-url <url>           Override release download base URL (https:// or file://)
  --dry-run                  Print resolved asset URLs and install paths without modifying disk
  -h, --help                 Show this help text
EOF
}

die() {
  printf 'markovstudio install: %s\n' "$*" >&2
  exit 1
}

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "required command not found: $1"
}

validate_repo() {
  case "$1" in
    *..*|*/*/*|/*|*/) die "invalid --repo '$1' (expected owner/name)" ;;
  esac
  printf '%s' "$1" | grep -Eq '^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$' \
    || die "invalid --repo '$1' (expected owner/name)"
}

validate_tag() {
  case "$1" in
    ""|*/*|*\\*|*..*) die "invalid --version '$1'" ;;
  esac
  printf '%s' "$1" | grep -Eq '^[A-Za-z0-9._+-]+$' || die "invalid --version '$1'"
}

strip_trailing_slash() {
  p="$1"
  while [ "$p" != "/" ] && [ "${p%/}" != "$p" ]; do
    p="${p%/}"
  done
  printf '%s' "$p"
}

normalize_tag() {
  case "$1" in
    [0-9]*) printf 'v%s' "$1" ;;
    *) printf '%s' "$1" ;;
  esac
}

# Normalize PEP 440 tags (`v0.2.0a5`, `v0.2.0a5-preview.1`, bare `0.2.0a5`) and npm semver tags
# (`v0.2.0-alpha.5`, case-insensitive) to the asset filename semver (`0.2.0-alpha.5`).
tag_to_semver() {
  raw="$(printf '%s' "${1#[vV]}" | tr 'A-Z' 'a-z')"
  # Already canonical npm semver (`X.Y.Z` or `X.Y.Z-(alpha|beta|rc).N`).
  if printf '%s' "$raw" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+(-(alpha|beta|rc)\.[0-9]+)?$'; then
    printf '%s' "$raw"
    return 0
  fi
  # Strip optional release-channel suffix (`0.2.0a5-preview.1` -> `0.2.0a5`).
  core="${raw%%-*}"
  if printf '%s' "$core" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+(a|b|rc)[0-9]+$'; then
    printf '%s' "$core" | awk '
      {
        if (match($0, /^([0-9]+\.[0-9]+\.[0-9]+)(rc)([0-9]+)$/)) {
          sub(/rc/, "-rc.", $0); print; exit
        }
        if (match($0, /^([0-9]+\.[0-9]+\.[0-9]+)a([0-9]+)$/)) {
          sub(/a/, "-alpha.", $0); print; exit
        }
        if (match($0, /^([0-9]+\.[0-9]+\.[0-9]+)b([0-9]+)$/)) {
          sub(/b/, "-beta.", $0); print; exit
        }
        print
      }'
    return 0
  fi
  if printf '%s' "$core" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$'; then
    printf '%s' "$core"
    return 0
  fi
  printf '%s' "$raw"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --version)
      [ $# -ge 2 ] || die "--version requires a value"
      VERSION="$2"
      shift 2
      ;;
    --version=*)
      VERSION="${1#--version=}"
      shift
      ;;
    --repo)
      [ $# -ge 2 ] || die "--repo requires a value"
      REPO="$2"
      shift 2
      ;;
    --repo=*)
      REPO="${1#--repo=}"
      shift
      ;;
    --method)
      [ $# -ge 2 ] || die "--method requires native or appimage"
      METHOD="$2"
      shift 2
      ;;
    --method=*)
      METHOD="${1#--method=}"
      shift
      ;;
    --install-dir)
      [ $# -ge 2 ] || die "--install-dir requires a path"
      INSTALL_DIR="$2"
      shift 2
      ;;
    --install-dir=*)
      INSTALL_DIR="${1#--install-dir=}"
      shift
      ;;
    --bin-dir)
      [ $# -ge 2 ] || die "--bin-dir requires a path"
      BIN_DIR="$2"
      shift 2
      ;;
    --bin-dir=*)
      BIN_DIR="${1#--bin-dir=}"
      shift
      ;;
    --base-url)
      [ $# -ge 2 ] || die "--base-url requires a URL"
      BASE_URL="$2"
      shift 2
      ;;
    --base-url=*)
      BASE_URL="${1#--base-url=}"
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "unknown option: $1"
      ;;
  esac
done

validate_repo "$REPO"
if [ "$VERSION" != "latest" ]; then
  validate_tag "$VERSION"
fi

OS_RAW="$(uname -s)"
ARCH_RAW="$(uname -m)"

case "$ARCH_RAW" in
  x86_64|amd64) ARCH="x64" ;;
  arm64|aarch64)
    die "MarkovStudio installers currently ship x64 builds only (detected $ARCH_RAW)."
    ;;
  *)
    die "unsupported CPU architecture: $ARCH_RAW (x64 required)"
    ;;
esac

case "$OS_RAW" in
  Linux) PLATFORM="linux-$ARCH" ;;
  Darwin) PLATFORM="macos-$ARCH" ;;
  *)
    die "unsupported operating system: $OS_RAW (use install.ps1 on Windows)"
    ;;
esac

case "$METHOD" in
  native|appimage) ;;
  *) die "invalid --method '$METHOD' (expected native or appimage)" ;;
esac

if [ "$PLATFORM" = "macos-x64" ] && [ "$METHOD" = "appimage" ]; then
  die "--method appimage is only supported on Linux"
fi

if [ -n "$BASE_URL" ]; then
  case "$BASE_URL" in
    https://*|file:///*|file://localhost/*) ;;
    file://*) die "remote file:// hosts are not allowed (use file:///path)" ;;
    *) die "--base-url must use https:// or file:///" ;;
  esac
fi

decode_file_uri() {
  uri="$1"
  case "$uri" in
    file://localhost/*) rest="/${uri#file://localhost/}" ;;
    file:///*) rest="/${uri#file:///}" ;;
    *) die "invalid local file URI: $uri" ;;
  esac
  # Decode %20 spaces commonly emitted by URI formatters.
  printf '%s' "$rest" | awk '{ gsub(/%20/, " "); print }'
}

fetch_file() {
  src="$1"
  dst="$2"
  case "$src" in
    file://*)
      local_path="$(decode_file_uri "$src")"
      [ -f "$local_path" ] || die "local asset not found: $local_path"
      cp "$local_path" "$dst"
      ;;
    https://*)
      need_cmd curl
      curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
        --tlsv1.2 --retry 3 -o "$dst" "$src"
      ;;
    *)
      die "refusing non-HTTPS download URL: $src"
      ;;
  esac
}

resolve_version() {
  if [ "$VERSION" != "latest" ]; then
    normalize_tag "$VERSION"
    return 0
  fi
  [ -z "$BASE_URL" ] || die "--version must be specified when using --base-url"
  need_cmd curl
  api_url="https://api.github.com/repos/$REPO/releases/latest"
  tag="$(curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --tlsv1.2 \
    -H 'Accept: application/vnd.github+json' "$api_url" \
    | sed -n 's/^[[:space:]]*"tag_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' \
    | head -n 1)"
  [ -n "$tag" ] || die "could not resolve latest release tag from $api_url (pass --version <tag>)"
  validate_tag "$tag"
  printf '%s' "$tag"
}

sha256_file() {
  target="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$target" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$target" | awk '{print $1}'
  else
    die "either sha256sum or shasum is required for SHA-256 verification"
  fi
}

verify_sha256() {
  artifact_path="$1"
  sum_path="$2"
  expected_name="$(basename "$artifact_path")"
  line="$(tr -d '\r' < "$sum_path" | awk 'NR==1 {print}')"
  expected="$(printf '%s\n' "$line" | awk '{print $1}')"
  recorded_name="$(printf '%s\n' "$line" | awk '{ $1=""; sub(/^[[:space:]]+\*?/, ""); print }')"
  case "$expected" in
    *[!0-9a-fA-F]*|"")
      die "invalid SHA-256 checksum file: $sum_path"
      ;;
  esac
  [ "${#expected}" -eq 64 ] || die "invalid SHA-256 digest length in $sum_path"
  if [ -n "$recorded_name" ] && [ "$(basename "$recorded_name")" != "$expected_name" ]; then
    die "SHA-256 checksum filename mismatch: expected $expected_name, got $recorded_name"
  fi
  actual="$(sha256_file "$artifact_path")"
  expected_lc="$(printf '%s' "$expected" | tr 'A-F' 'a-f')"
  actual_lc="$(printf '%s' "$actual" | tr 'A-F' 'a-f')"
  [ "$actual_lc" = "$expected_lc" ] \
    || die "SHA-256 mismatch for $expected_name: expected $expected_lc, got $actual_lc"
}

extract_tar_zst() {
  archive="$1"
  dest="$2"
  tmp_tar="$3"
  mkdir -p "$dest"
  if command -v zstd >/dev/null 2>&1; then
    # Decompress to a temp tar file so zstd failures are never masked by a POSIX pipe.
    zstd -dc "$archive" > "$tmp_tar"
    if tar --help 2>/dev/null | grep -q -- '--no-same-owner'; then
      tar --no-same-owner --no-same-permissions -xf "$tmp_tar" -C "$dest"
    else
      tar -o -xf "$tmp_tar" -C "$dest"
    fi
    rm -f "$tmp_tar"
  elif tar --help 2>/dev/null | grep -q -- '--zstd'; then
    if tar --help 2>/dev/null | grep -q -- '--no-same-owner'; then
      tar --zstd --no-same-owner --no-same-permissions -xf "$archive" -C "$dest"
    else
      tar --zstd -o -xf "$archive" -C "$dest"
    fi
  elif [ "$PLATFORM" = "macos-x64" ] || tar --version 2>/dev/null | grep -qi 'bsdtar'; then
    # Stock macOS `/usr/bin/tar` (libarchive bsdtar) unpacks .tar.zst natively without `--zstd`.
    tar -o -xf "$archive" -C "$dest"
  else
    die "zstd (or tar with zstd support) is required to unpack $(basename "$archive")"
  fi
}

# Rewrite the `Exec=` line of a freedesktop .desktop file without `sed` or `awk -v` escape injection,
# escaping `%` -> `%%` and quoting per the Desktop Entry specification.
write_desktop_entry() {
  src="$1"
  dst="$2"
  exec_bin="$3"
  case "$exec_bin" in
    *"
"*) die "install path cannot contain a newline" ;;
  esac
  MARKOV_EXEC_BIN="$exec_bin" awk '
    BEGIN {
      bin = ENVIRON["MARKOV_EXEC_BIN"]
      gsub(/%/, "%%", bin)
      needs_quote = (bin ~ /[ \t\n"\047\\><~|&;$*?#()`]/)
      q = bin
      gsub(/\\/, "\\\\", q)
      gsub(/"/, "\\\"", q)
      gsub(/\$/, "\\$", q)
      gsub(/`/, "\\`", q)
      exec_val = needs_quote ? ("\"" q "\"") : bin
    }
    /^Exec=/ { print "Exec=" exec_val " %u"; next }
    { print }
  ' "$src" > "$dst"
  chmod 0644 "$dst"
}

TAG="$(resolve_version)"
SEMVER="$(tag_to_semver "$TAG")"

case "$PLATFORM:$METHOD" in
  linux-x64:native)
    ASSET="MarkovStudio-${SEMVER}-linux-x64.tar.zst"
    XDG_DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
    TARGET_DIR="${INSTALL_DIR:-$XDG_DATA/markovstudio-app}"
    ;;
  linux-x64:appimage)
    ASSET="MarkovStudio-${SEMVER}-linux-x64.AppImage"
    TARGET_DIR="$BIN_DIR"
    ;;
  macos-x64:native)
    ASSET="MarkovStudio-${SEMVER}-macos-x64.tar.zst"
    if [ -n "$INSTALL_DIR" ]; then
      TARGET_DIR="$INSTALL_DIR"
    elif [ -w "/Applications" ]; then
      TARGET_DIR="/Applications"
    else
      TARGET_DIR="$HOME/Applications"
    fi
    ;;
  *)
    die "unsupported install combination: $PLATFORM / $METHOD"
    ;;
esac

TARGET_DIR="$(strip_trailing_slash "$TARGET_DIR")"
BIN_DIR="$(strip_trailing_slash "$BIN_DIR")"
[ "$TARGET_DIR" != "/" ] || die "refusing to install directly into /"

if [ -n "$BASE_URL" ]; then
  DOWNLOAD_ROOT="${BASE_URL%/}"
else
  DOWNLOAD_ROOT="https://github.com/$REPO/releases/download/$TAG"
fi

ASSET_URL="$DOWNLOAD_ROOT/$ASSET"
SUM_URL="$DOWNLOAD_ROOT/$ASSET.sha256"

if [ "$DRY_RUN" -eq 1 ]; then
  printf 'platform=%s\nmethod=%s\ntag=%s\nversion=%s\nasset_url=%s\nsha256_url=%s\ninstall_dir=%s\nbin_dir=%s\n' \
    "$PLATFORM" "$METHOD" "$TAG" "$SEMVER" "$ASSET_URL" "$SUM_URL" "$TARGET_DIR" "$BIN_DIR"
  exit 0
fi

# Stage inside the same filesystem as TARGET_DIR so final `mv` is atomic (never cross-FS copy).
mkdir -p "$BIN_DIR"
if [ "$PLATFORM" = "linux-x64" ] && [ "$METHOD" = "appimage" ]; then
  STAGE_PARENT="$BIN_DIR"
elif [ "$PLATFORM" = "linux-x64" ]; then
  STAGE_PARENT="$(dirname "$TARGET_DIR")"
  mkdir -p "$STAGE_PARENT"
else
  STAGE_PARENT="$TARGET_DIR"
  mkdir -p "$STAGE_PARENT"
fi

WORK="$(mktemp -d "$STAGE_PARENT/.markovstudio-install.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT INT TERM

printf 'Downloading %s...\n' "$ASSET"
fetch_file "$ASSET_URL" "$WORK/$ASSET"
fetch_file "$SUM_URL" "$WORK/$ASSET.sha256"
verify_sha256 "$WORK/$ASSET" "$WORK/$ASSET.sha256"
printf 'Verified SHA-256 checksum for %s.\n' "$ASSET"

if [ "$PLATFORM" = "linux-x64" ] && [ "$METHOD" = "appimage" ]; then
  cp "$WORK/$ASSET" "$WORK/markovstudio.bin"
  chmod 0755 "$WORK/markovstudio.bin"
  mv -f "$WORK/markovstudio.bin" "$BIN_DIR/markovstudio"
  INSTALLED_BIN="$BIN_DIR/markovstudio"
elif [ "$PLATFORM" = "linux-x64" ]; then
  STAGE="$WORK/stage"
  extract_tar_zst "$WORK/$ASSET" "$STAGE" "$WORK/payload.tar"
  [ -x "$STAGE/bin/markovstudio" ] || die "archive did not contain bin/markovstudio"
  BACKUP="${TARGET_DIR}.prev.$$"
  rm -rf "$BACKUP"
  if [ -e "$TARGET_DIR" ]; then
    mv "$TARGET_DIR" "$BACKUP"
  fi
  if ! mv "$STAGE" "$TARGET_DIR"; then
    rm -rf "$TARGET_DIR"
    [ -e "$BACKUP" ] && mv "$BACKUP" "$TARGET_DIR" || true
    die "failed to move staged installation into $TARGET_DIR"
  fi
  rm -rf "$BACKUP"
  ln -sfn "$TARGET_DIR/bin/markovstudio" "$BIN_DIR/markovstudio"
  INSTALLED_BIN="$BIN_DIR/markovstudio"

  XDG_DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
  if [ -d "$TARGET_DIR/share/icons/hicolor" ]; then
    mkdir -p "$XDG_DATA/icons/hicolor"
    cp -R "$TARGET_DIR/share/icons/hicolor/." "$XDG_DATA/icons/hicolor/"
  fi
  DESKTOP_SRC="$TARGET_DIR/share/applications/org.markovstudio.desktop.desktop"
  if [ -f "$DESKTOP_SRC" ]; then
    mkdir -p "$XDG_DATA/applications"
    write_desktop_entry "$DESKTOP_SRC" \
      "$XDG_DATA/applications/org.markovstudio.desktop.desktop" \
      "$TARGET_DIR/bin/markovstudio"
    if command -v update-desktop-database >/dev/null 2>&1; then
      update-desktop-database -q "$XDG_DATA/applications" 2>/dev/null || true
    fi
  fi
else
  STAGE="$WORK/stage"
  extract_tar_zst "$WORK/$ASSET" "$STAGE" "$WORK/payload.tar"
  [ -x "$STAGE/MarkovStudio.app/Contents/MacOS/MarkovStudio" ] \
    || die "archive did not contain MarkovStudio.app/Contents/MacOS/MarkovStudio"
  DEST_APP="$TARGET_DIR/MarkovStudio.app"
  BACKUP="${DEST_APP}.prev.$$"
  rm -rf "$BACKUP"
  if [ -e "$DEST_APP" ]; then
    mv "$DEST_APP" "$BACKUP"
  fi
  if ! mv "$STAGE/MarkovStudio.app" "$DEST_APP"; then
    rm -rf "$DEST_APP"
    [ -e "$BACKUP" ] && mv "$BACKUP" "$DEST_APP" || true
    die "failed to install MarkovStudio.app into $TARGET_DIR"
  fi
  rm -rf "$BACKUP"
  ln -sfn "$DEST_APP/Contents/MacOS/MarkovStudio" "$BIN_DIR/markovstudio"
  INSTALLED_BIN="$BIN_DIR/markovstudio"
fi

printf '\nInstalled MarkovStudio %s (%s) -> %s\n' "$SEMVER" "$PLATFORM" "$INSTALLED_BIN"
case ":${PATH:-}:" in
  *":$BIN_DIR:"*) ;;
  *)
    printf 'Add %s to your PATH to launch with `markovstudio`:\n' "$BIN_DIR"
    printf '  export PATH="%s:$PATH"\n' "$BIN_DIR"
    ;;
esac
if [ -d "${MARKOV_HOME:-$HOME/.markov}" ]; then
  printf 'Note: existing data detected at %s. Back it up before upgrading from Electron v2.5.1.\n' \
    "${MARKOV_HOME:-$HOME/.markov}"
fi
