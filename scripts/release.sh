#!/usr/bin/env bash
# Build DependencyManager-<version>.zip (local version of .github/workflows/release.yml).
#
# Usage: tools/release.sh 1.2.0
#
# Needs: bash, GNU coreutils, GNU sed, GNU grep, GNU gzip, and Qt 6 lrelease
# (only when there are translations other than English). Info-ZIP is not GPL,
# so the zip container is written here around gzip's deflate output.
# The syntax is POSIX sh. Set LRELEASE=/path/to/lrelease if it is not found.

set -eu
LC_ALL=C
export LC_ALL
unset GZIP

die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[ "$#" -eq 1 ] || die "usage: $0 <version>"
VERSION=$1
case $VERSION in *'
'*) die "the version must be a single line" ;; esac
printf '%s\n' "$VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+([-.][0-9A-Za-z.]+)?$' ||
    die "'$VERSION' is not a version like 1.2.0"

cd "$(dirname "$0")/.."
ROOT=$(pwd)
STAGE=$ROOT/build/package
WORK=$ROOT/build/zipwork
OUT=$ROOT/DependencyManager-$VERSION.zip
PLUGIN=plugins/dependency_manager

rm -rf "$STAGE" "$WORK"
mkdir -p "$STAGE/$PLUGIN" "$WORK"
trap 'rm -rf "$WORK"' EXIT

# ---------------------------------------------------------------- staging

cp dependency_manager/*.py "$STAGE/$PLUGIN/"
rm -f "$STAGE/$PLUGIN/_selftest.py"

sed "s/^PLUGIN_VERSION = .*/PLUGIN_VERSION = \"$VERSION\"/" \
    dependency_manager/plugin.py > "$STAGE/$PLUGIN/plugin.py"
grep -Fqx "PLUGIN_VERSION = \"$VERSION\"" "$STAGE/$PLUGIN/plugin.py" ||
    die "could not set PLUGIN_VERSION"

# Compile every translation except the English source file.
for ts in translations/dependency_manager_*.ts; do
    [ -e "$ts" ] || continue
    case $ts in *_en.ts) continue ;; esac
    if [ -z "${LRELEASE:-}" ]; then
        LRELEASE=$(command -v lrelease6 || command -v lrelease || echo /usr/lib/qt6/bin/lrelease)
    fi
    command -v "$LRELEASE" > /dev/null || die "lrelease not found; set LRELEASE"
    mkdir -p "$STAGE/translations"
    name=${ts##*/}
    "$LRELEASE" "$ts" -qm "$STAGE/translations/${name%.ts}.qm"
done

# ---------------------------------------------------------------- zipping

# Write a number as 2 or 4 little-endian bytes.
byte() { printf "\\$(printf '%03o' "$(($1 & 255))")"; }
le16() { byte "$1"; byte "$(($1 >> 8))"; }
le32() { le16 "$(($1 & 65535))"; le16 "$(($1 >> 16))"; }
size_of() { echo $(($(wc -c < "$1"))); }

# MS-DOS timestamp of now.
read -r Y M D h m s <<STAMP
$(date '+%Y %m %d %H %M %S')
STAMP
DOS_TIME=$(((${h#0} << 11) | (${m#0} << 5) | (${s#0} / 2)))
DOS_DATE=$((((Y - 1980) << 9) | (${M#0} << 5) | ${D#0}))

# Fields shared by the local and central headers, from "version needed" to "extra length".
common_header() {
    le16 20; le16 0; le16 8          # version 2.0, no flags, deflate
    le16 "$DOS_TIME"; le16 "$DOS_DATE"
    cat "$WORK/crc"
    le32 "$csize"; le32 "$usize"
    le16 "${#entry}"; le16 0
}

: > "$WORK/data"
: > "$WORK/central"
count=0
cd "$STAGE"
for entry in "$PLUGIN"/*.py translations/*.qm; do
    [ -f "$entry" ] || continue
    gzip -n -9 -c "$entry" > "$WORK/gz"
    # gzip -n output: 10-byte header, deflate stream, CRC-32, size.
    csize=$(($(size_of "$WORK/gz") - 18))
    usize=$(size_of "$entry")
    tail -c 8 "$WORK/gz" | head -c 4 > "$WORK/crc"
    offset=$(size_of "$WORK/data")

    {
        printf 'PK\003\004'
        common_header
        printf '%s' "$entry"
        tail -c +11 "$WORK/gz" | head -c "$csize"
    } >> "$WORK/data"

    {
        printf 'PK\001\002'
        le16 20
        common_header
        le16 0; le16 0; le16 0       # comment, disk, internal attributes
        le32 0; le32 "$offset"       # external attributes, header offset
        printf '%s' "$entry"
    } >> "$WORK/central"

    count=$((count + 1))
    printf '  %s\n' "$entry"
done

{
    cat "$WORK/data" "$WORK/central"
    printf 'PK\005\006'
    le16 0; le16 0; le16 "$count"; le16 "$count"
    le32 "$(size_of "$WORK/central")"
    le32 "$(size_of "$WORK/data")"
    le16 0
} > "$WORK/release.zip"
mv "$WORK/release.zip" "$OUT"

printf 'wrote %s (%d files)\n' "$OUT" "$count"
