#!/usr/bin/env bash
# Cut the chosen takes in tools/videogen/out/<clip>.mp4 into JPEG frames for
# landing/index.html (the film page) and write landing/flight/manifest.js (works from file:// too).
# Usage: tools/videogen/frames.sh [fps] [width]   (defaults 20 fps, 1280 px)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SRC="$ROOT/tools/videogen/out"
DST="$ROOT/landing/flight"
FPS="${1:-20}"
WIDTH="${2:-1280}"
CLIPS=(cruise cabin cockpit lisbon ramp faro_land faro_hospital faro_wait)

mkdir -p "$DST"
entries=()
for c in "${CLIPS[@]}"; do
  [ -f "$SRC/$c.mp4" ] || { echo "skip $c (no $c.mp4)"; continue; }
  mkdir -p "$DST/$c"
  find "$DST/$c" -name '*.jpg' -delete
  ffmpeg -hide_banner -loglevel error -y -i "$SRC/$c.mp4" \
    -vf "fps=$FPS,scale=$WIDTH:-2" -q:v 5 "$DST/$c/%04d.jpg"
  n=$(find "$DST/$c" -name '*.jpg' | wc -l | tr -d ' ')
  echo "$c: $n frames, $(du -sh "$DST/$c" | cut -f1)"
  entries+=("\"$c\": {\"frames\": $n, \"fps\": $FPS}")
done
( IFS=,; echo "window.FLIGHT_MANIFEST = {${entries[*]}};" ) > "$DST/manifest.js"
echo "total $(du -sh "$DST" | cut -f1)"
