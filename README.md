# Goodwill Radar

Finds ShopGoodwill flips and wishlist items, values them against real eBay sold prices, does the profit math,
and puts it all in a private phone app with push alerts. San Diego pickup-only listings get scanned first and
every one of them is evaluated.

## What's in here

| Path | What it is |
|---|---|
| `app/sgw.py` | ShopGoodwill search client with spacing, budgets, Retry-After, backoff and a circuit breaker |
| `app/profiles.py` | Every search and interest (Wu-Tang, Mac Miller, vinyl, DJ gear, GPUs, cameras, tools...). Editable in Settings |
| `app/collector.py` | Scan queue, saved-auction refresh, closing-time analysis |
| `app/pipeline.py` | Ingest > text score > photo analysis > valuation > profit > alerts |
| `app/vision.py` | Photo identification on your 4080 via Ollama; optional external fallback |
| `app/valuation.py` | Sold comps (manual, SoldComps, eBay Marketplace Insights), Discogs asking prices, stats |
| `app/economics.py` | Deterministic profit and max-bid math, ranking |
| `app/bidding.py` | Manual / assisted / auto (simulation) bidding, spending limits, audit log |
| `app/notify.py` | Web Push + optional email, dedupe, quiet hours |
| `app/digest.py` | Evening digest, performance stats, search suggestions |
| `app/worker.py` | Scheduler (Pacific time, DST-safe) |
| `app/main.py` | API + PWA server |
| `static/` | The app (installable on iPhone, works on desktop) |
| `tests/` | 33 automated tests |

## Deploy on the VPS (srv1734204)

```bash
git clone <this repo> /opt/goodwill-radar && cd /opt/goodwill-radar
cp .env.example .env && nano .env          # APP_PASSWORD, SECRET_KEY, TS_AUTHKEY at minimum
docker compose up -d --build
docker logs goodwill-radar-ts 2>&1 | grep -i "ts.net"   # your private HTTPS address
```

Then put that address in `.env` as `PUBLIC_BASE_URL` and run `docker compose up -d` again.

Nothing listens on a public port. You reach it at `https://goodwill-radar.<tailnet>.ts.net` from any device on
your Tailscale network (phone, desktop). Tailscale must have **HTTPS certificates** turned on
(admin console > DNS > HTTPS Certificates). From the VPS itself: `curl 127.0.0.1:8160/api/health`.

If you can't use `build:` (Hostinger Docker Manager), `python deploy/build_compose.py > compose.yml` produces a
self-contained compose file that runs on the stock python image.

## iPhone setup

1. Open the ts.net address in Safari (Tailscale on).
2. Share > **Add to Home Screen**. Open Radar from the icon.
3. More > Settings > **Enable push on this device**, then **Send test**.

## Photo analysis on the 4080

On the Windows desktop: set the environment variable `OLLAMA_HOST=0.0.0.0`, restart Ollama, then
`ollama pull qwen2.5vl:7b`. The VPS reaches it at `100.102.179.108:11434` through Tailscale.
System health shows whether it's reachable and whether the model is installed.

## First run checklist

1. Settings > paste your San Diego pickup-only advanced-search link (or type the seller number).
2. Settings > turn on **Live collection** when you're comfortable with the access notes below.
3. Settings > turn off **Sample data** once real listings show up.
4. Add `SOLDCOMPS_API_KEY` and `DISCOGS_TOKEN` to `.env` for automatic comps.

## Access notes (verified Dec 9, 2026)

- **ShopGoodwill search** works from a server IP through the public endpoint the site itself uses. No login.
  No official API exists. The website's robots.txt asks crawlers for a 120 second delay, so that's the default
  spacing (one request at a time, 30/hour, 400/day). The search host has no robots.txt.
- **Item detail pages** are behind Azure's firewall for server IPs (HTTP 403). The app does not try to get around
  it, so it never gets descriptions, extra photos or exact shipping quotes. Shipping is estimated and labeled.
- **ShopGoodwill terms**: the terms page couldn't be retrieved for review. That's why live collection ships off.
- **Any firewall page, CAPTCHA, 403 or 429 stops collection** and sends you an alert. No proxies, IP rotation,
  fingerprint spoofing or CAPTCHA solving, ever.
- **eBay sold data**: eBay's Marketplace Insights API is limited release and generally refused. eBay's user
  agreement bans scraping, so the app doesn't scrape eBay. Sold comps come from SoldComps (a third-party
  service, your call) or from comps you paste in. Best Offer sales without a known accepted price are excluded.
- **Discogs** has no sold-history API. Its marketplace prices are labeled ASKING and never treated as sales.
- **Bidding**: ShopGoodwill uses proxy bidding on every auction, so stepping your bid up in small chunks gains
  nothing. Enter your full max once, late. There's no authorized way to bid by software, so auto mode is a
  simulation that logs what it would have done. Real automated submission is hard-disabled.
- **Auction results**: public search can't show who won. Mark wins with "Purchased".

## Implemented vs not available

| Feature | Status |
|---|---|
| San Diego pickup scan, every listing evaluated | Done (needs the seller ID) |
| Targeted nationwide searches, 30+ profiles | Done |
| Bulk lot detection, conservative lot math | Done |
| Photo analysis on the local GPU, stronger-model escalation | Done (needs Ollama reachable) |
| eBay sold comps | Done via SoldComps / manual entry; eBay's own API not available |
| Discogs record pricing | Done (asking prices, labeled) |
| Profit, ROI, max bid, as-is value | Done |
| Resale and Wishlist feeds, filters, saved, dismiss, notes | Done |
| PWA install + push notifications | Done (needs HTTPS via Tailscale) |
| Email alerts | Done (needs Gmail app password) |
| Evening digest + history | Done |
| Manual + assisted bidding, spending limits, emergency stop, audit | Done |
| Automatic bid submission | Not available (no authorized mechanism); simulation only |
| Closing-time analysis + schedule optimizer | Done (needs ~7 days of data) |
| Purchase/resale tracking, realized vs estimated, suggestions | Done |
| Item descriptions / full galleries / exact shipping | Not available (firewall) |

## Run tests

```bash
pip install -r requirements.txt pytest && pytest -q
```
