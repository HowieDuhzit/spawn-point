#!/usr/bin/env bash
# Upload output/spawn-point.iso to Cloudflare R2 and link it from the matching
# GitHub release. GitHub caps release files at 2 GiB; the ISO is ~7 GiB.
#
#   scripts/publish-iso.sh            upload the built ISO for its Spawn Point version
#
# Needs: the ISO built (./build-spawn-iso.sh --build), the GitHub release
# v<version> (scripts/make-ota.py + gh release create), Docker (rclone runs in a
# container; nothing is installed on this machine), and a 1Password item
# "Spawn Point R2" in the Private vault with these fields:
#   account_id         Cloudflare account ID
#   access_key_id      R2 API token's access key ID (Object Read & Write, this bucket only)
#   secret_access_key  R2 API token's secret access key
#   bucket             bucket name
#   public_url         the bucket's public base URL (r2.dev or a custom domain)
# The credentials go to the container through a 0600 env file that is removed
# on exit, never on a command line.
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
ISO="$ROOT/output/spawn-point.iso"
RELEASE="$ROOT/upstream/configs/airootfs/usr/share/spawn-kiosk-payload/usr/local/share/spawn-kiosk/ota/release.json"
RCLONE_IMAGE=rclone/rclone:1.68.2
REPO=HowieDuhzit/spawn-point
ITEM="op://Private/Spawn Point R2"

[[ -f $ISO && -f $ISO.sha256 ]] || { echo "publish-iso: build the ISO first" >&2; exit 2; }
(cd "$ROOT/output" && sha256sum -c --quiet spawn-point.iso.sha256) || { echo "publish-iso: ISO checksum mismatch" >&2; exit 2; }
version=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$RELEASE")
gh release view "v$version" --repo "$REPO" >/dev/null || { echo "publish-iso: no GitHub release v$version yet" >&2; exit 2; }
name="spawn-point-$version.iso"
sha=$(cut -d' ' -f1 "$ISO.sha256")

env_file=$(mktemp)
trap 'rm -f -- "$env_file"' EXIT
chmod 600 "$env_file"
field() { op read "$ITEM/$1"; }
account=$(field account_id); bucket=$(field bucket); public=$(field public_url)
[[ $public == https://* ]] || public="https://${public#http://}"
{
  echo "RCLONE_CONFIG_R2_TYPE=s3"
  echo "RCLONE_CONFIG_R2_PROVIDER=Cloudflare"
  echo "RCLONE_CONFIG_R2_ENDPOINT=https://$account.r2.cloudflarestorage.com"
  echo "RCLONE_CONFIG_R2_ACCESS_KEY_ID=$(field access_key_id)"
  echo "RCLONE_CONFIG_R2_SECRET_ACCESS_KEY=$(field secret_access_key)"
  echo "RCLONE_CONFIG_R2_NO_CHECK_BUCKET=true"
} >"$env_file"

printf '%s  %s\n' "$sha" "$name" >"$ROOT/output/$name.sha256"
echo "publish-iso: uploading $name ($(du -h "$ISO" | cut -f1)) to R2 bucket $bucket"
sudo -n docker run --rm --env-file "$env_file" -v "$ROOT/output:/data:ro" "$RCLONE_IMAGE" \
  copyto /data/spawn-point.iso "r2:$bucket/$name" --s3-chunk-size 64M --progress --checksum
sudo -n docker run --rm --env-file "$env_file" -v "$ROOT/output:/data:ro" "$RCLONE_IMAGE" \
  copyto "/data/$name.sha256" "r2:$bucket/$name.sha256"

url="${public%/}/$name"
echo "publish-iso: checking $url"
remote=$(curl -fsSL --max-time 60 "$url.sha256" | cut -d' ' -f1)
[[ $remote == "$sha" ]] || { echo "publish-iso: public checksum file does not match ($remote)" >&2; exit 1; }
size=$(curl -fsSIL --max-time 60 "$url" | awk 'tolower($1)=="content-length:"{v=$2} END{print v+0}')
[[ $size == "$(stat -c %s "$ISO")" ]] || { echo "publish-iso: public ISO size $size does not match" >&2; exit 1; }

gh release upload "v$version" "$ROOT/output/$name.sha256" --repo "$REPO" --clobber
notes=$(gh release view "v$version" --repo "$REPO" --json body -q .body | sed '/^<!-- iso -->/,/^<!-- \/iso -->/d')
gh release edit "v$version" --repo "$REPO" --notes "$(printf '%s\n\n<!-- iso -->\n## Install Spawn Point\n\n**[Download spawn-point.iso](%s)** (%s, SHA-256 `%s`). Flash it with [balenaEtcher](https://etcher.balena.io/), then follow the [README](https://github.com/%s#readme).\n<!-- /iso -->\n' \
  "$notes" "$url" "$(du -h "$ISO" | cut -f1)" "$sha" "$REPO")"
echo "publish-iso: $url linked from v$version"
