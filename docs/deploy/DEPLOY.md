# Deploying the LifeGuard demo site (Cloudflare Pages)

This puts two pages online: the scroll-driven scenario film and the data-layer animation. Both are plain static files, with no server, API, database or build tool. The layer, the alerts app and the dev console are **not** part of this deploy.

| URL path | Page | Source in the repo |
|---|---|---|
| `/` (`/index.html`) | Scenario film: heart attack in flight, choose Lisbon or Faro | `landing/index.html` |
| `/presentation/data-layer-animation.html` | Data-layer animation (opened by "Explore the data layer →" at the end of the Lisbon branch) | `presentation/data-layer-animation.html` |

## Files that get deployed

`scripts/build_cf_site.sh` copies exactly these into `dist/cf-site/` (about 1,115 files, 72 MB):

| In `dist/cf-site/` | Copied from | What it is |
|---|---|---|
| `index.html` | `landing/index.html` | the film page |
| `flight/<clip>/NNNN.jpg` | `landing/flight/` | the film, cut into JPEG frames (8 clips, 20 fps, 1280 px) |
| `flight/manifest.js` | `landing/flight/manifest.js` | frame count per clip, read by the film page |
| `vendor/gsap/` | `landing/vendor/gsap/` | GSAP, bundled locally (no CDN) |
| `presentation/data-layer-animation.html` | `presentation/data-layer-animation.html` | the animation (a real copy, not the `landing/presentation` symlink) |
| `_headers` | written by the script | Cloudflare header rules: cache `flight/*` and `vendor/*` for one day |

The animation's backdrop reuses `flight/ramp/0101.jpg`, and its "Back to the scenario" button links to `../index.html`. Keep the folder layout above, or both break.

Nothing else from `landing/` is published. `landing/tmp-index.html` (the older platform landing), `aircraft.html` and `data-layer-basic.html` stay local.

## What you need

- A Cloudflare account with access to the zone (domain) we use.
- Node.js 18+ (for `npx wrangler`). No global install is needed.
- This repo, with `landing/flight/` present: the frames are committed.

## First deploy

```bash
# 1. Build the folder
scripts/build_cf_site.sh

# 2. Log in to Cloudflare (opens a browser once)
npx wrangler login

# 3. Create the Pages project once (the name becomes <name>.pages.dev)
npx wrangler pages project create lifeguard --production-branch main

# 4. Upload as a production deployment
npx wrangler pages deploy dist/cf-site --project-name lifeguard --branch main
```

Wrangler prints the URL, e.g. `https://lifeguard.pages.dev`.

Use Wrangler, not the dashboard's drag-and-drop upload: drag-and-drop accepts at most 1,000 files, and this site has more.

## Put it on our domain

1. In the Cloudflare dashboard, go to **Workers & Pages → lifeguard → Custom domains → Set up a custom domain**.
2. Enter the hostname, e.g. `demo.<our-domain>`, or the bare domain.
3. Because the domain's DNS is already on Cloudflare, it creates the CNAME record and the TLS certificate itself. Usually this takes a few minutes.

## Updating the site

After any change to the film page, the frames or the animation:

```bash
scripts/build_cf_site.sh
npx wrangler pages deploy dist/cf-site --project-name lifeguard --branch main
```

Every deploy is kept. To roll back, open **Workers & Pages → lifeguard → Deployments** and choose "Rollback" on an older one.

If the film itself changes, re-cut the frames first with `tools/videogen/frames.sh`. It reads the takes from `tools/videogen/out/` (git-ignored, so only on the machine that generated them) and rewrites `landing/flight/` and `manifest.js`.

## Check after deploying

1. Open `/`. The hero "Heart attack at 11,000 m." shows, and the "Loading footage…" label disappears.
2. Scroll to the decision and pick **Lisbon**. The landing plays, then the outcome card shows.
3. Click **Explore the data layer →**. The animation opens with the dimmed ramp photo behind it.
4. Click **↺ Back to the scenario**. The film opens again.
5. Do the same on a phone (about 400 px wide).

## Local preview

```bash
cd dist/cf-site && python3 -m http.server 8790
# open http://127.0.0.1:8790/
```

`_headers` is ignored locally; it only matters on Cloudflare.

## Limits and notes

- **Size:** 72 MB of frames. On weak venue wifi the first scroll can stutter, so open the page once before presenting. Cloudflare's free plan allows 20,000 files and 25 MB per file; we are far below both.
- **Public:** anyone with the URL can see the site. The footage is AI-generated and the scenario is illustrative. Both pages say so; keep those notes.
- **Cache:** frames are cached for a day. If you re-render the frames under the same names, viewers may see old frames until their cache expires. A hard refresh fixes it.
- **`dist/` is git-ignored.** Always rebuild before you deploy; never edit `dist/cf-site/` by hand.
