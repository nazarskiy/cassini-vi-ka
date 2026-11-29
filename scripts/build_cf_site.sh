#!/usr/bin/env bash
# Assemble the public demo site for Cloudflare Pages: the scenario film and the data-layer animation.
# Output: dist/cf-site (deploy with: npx wrangler pages deploy dist/cf-site --project-name lifeguard)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/dist/cf-site"

rm -rf "$OUT"
mkdir -p "$OUT/presentation" "$OUT/vendor"

cp "$ROOT/landing/index.html" "$OUT/index.html"
cp "$ROOT/landing/favicon.svg" "$ROOT/landing/favicon.ico" "$ROOT/landing/apple-touch-icon.png" "$OUT/"
cp -R "$ROOT/landing/flight" "$OUT/flight"
cp -R "$ROOT/landing/vendor/gsap" "$OUT/vendor/gsap"
# real file, not the landing/presentation symlink
cp "$ROOT/presentation/data-layer-animation.html" "$OUT/presentation/data-layer-animation.html"

# frames and gsap: cache for a day (re-rendered frames keep their names, so not immutable)
cat > "$OUT/_headers" <<'EOF'
/flight/*
  Cache-Control: public, max-age=86400
/vendor/*
  Cache-Control: public, max-age=86400
EOF

echo "Built $OUT: $(find "$OUT" -type f | wc -l | tr -d ' ') files, $(du -sh "$OUT" | cut -f1)"
