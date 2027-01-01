# Google Ads Competitor Daily Alerts (Zero-Server MIT GitHub Action)

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.10+ Stdlib Only](https://img.shields.io/badge/dependencies-0-2ea44f)](scripts/run_monitor.py)
[![Webhook Channels](https://img.shields.io/badge/alerts-Slack%20%7C%20Discord%20%7C%20Feishu%20%7C%20DingTalk-blueviolet)](#supported-webhook-channels)

<!-- APIFY_AFFILIATE_ANCHOR: append ?fpr=YOUR_ID to Apify links below once Wise affiliate is active -->

Automatically track when competitors launch **new Google Search, Display, or YouTube ads** and receive clean daily alerts in **Slack, Discord, Feishu (Lark), or DingTalk** — running entirely on **GitHub Actions** with **zero servers**, **zero external Python packages**, and **strict silence when no new ads are found**.

Powered by the `256 MB` pure-HTTP **[Google Ads Transparency Scraper & Monitor](https://apify.com/kkhome/google-ads-transparency-scraper)** (`onlyNewAds: true` with persistent Apify Key-Value Store deduplication so you never get alerted or billed twice for the same ad).

---

## 3-Minute Fork & Setup Guide

### Step 1: Fork This Repository
Click **Fork** in the top-right corner of GitHub.

### Step 2: Add Two Repository Secrets
Go to **Settings -> Secrets and variables -> Actions -> Secrets** and create:

| Secret Name | Where to Get It |
| :--- | :--- |
| `APIFY_TOKEN` | Create a free Apify account (**$5/month free credit included**) and copy your token from [Apify Console -> Integrations](https://console.apify.com/settings/integrations) <!-- APIFY_AFFILIATE_ANCHOR: signup/console ?fpr=YOUR_ID --> |
| `WEBHOOK_URL` | Create an incoming **HTTPS** webhook in Slack, Discord, Feishu/Lark, or DingTalk |

### Step 3: Set Your Competitor Domains (Repository Variables)
Go to **Settings -> Secrets and variables -> Actions -> Variables** and add:

| Variable Name | Example Value | Default |
| :--- | :--- | :--- |
| `COMPETITOR_DOMAINS` | `shopify.com,nike.com,klaviyo.com` | `shopify.com` |
| `ADS_REGION` | `US` (`ALL`, `GB`, `DE`, `FR`, `JP`, etc.) | `US` |
| `ADS_FORMAT` | `ALL` (`TEXT`, `IMAGE`, `VIDEO`) | `ALL` |
| `DAYS_BACK` | `14` (lookback window in UTC days; `0` = all time) | `14` |
| `MONITOR_NAME` | `daily-competitor-ads` (KVS dedup bucket) | `daily-competitor-ads` |
| `WEBHOOK_PLATFORM` | `auto` (`slack`, `discord`, `feishu`, `dingtalk`) | `auto` |
| `INCLUDE_CREATIVE_DETAILS` | `false` (`true` adds EU DSA impression ranges) | `false` |
| `ENRICH_LANDING_PAGES` | `false` (`true` runs direct 64KB UTM & pixel audit) | `false` |
| `MAX_RESULTS` | `50` | `50` |

### Step 4: Test Immediately
Open the **Actions** tab -> select **Daily Competitor Google Ads Alerts** -> click **Run workflow**.
- On the first run, the actor records seen Creative IDs in Apify's Named Key-Value Store (`seen_creatives`).
- Every subsequent daily run (UTC `09:00`) emits **only newly launched ads (`isNewAd: true`)**.
- If competitors launched **0 new ads**, the script stays **100% silent** — zero noisy "no ads found" messages.

---

## Transparent Pricing & Apify Free Tier Limits

We believe in being completely upfront about how the free tier works so there are zero surprises:

- **GitHub Actions Runner**: **$0** (standard library Python runs in ~3 seconds/day).
- **Apify Free Tier Preview**:
  - Includes **$5/month free platform credit**.
  - Because this workflow uses incremental deduplication (`onlyNewAds: true`) and/or multi-domain batching (`>1` domain), **Apify's Free tier cleanly caps each run to a 3-ad preview** (and truncates multi-domain lists to the first domain). This lets you verify end-to-end Slack/Discord/Feishu/DingTalk formatting for **$0** without errors.
- **Upgrading to Any Paid Apify Plan**:
  - Unlocks full multi-competitor domain lists, unlimited cross-run `onlyNewAds` tracking, EU DSA impression ranges, and up to **10,000 ads/run**.
  - Transparent Pay-Per-Event pricing on **[`kkhome/google-ads-transparency-scraper`](https://apify.com/kkhome/google-ads-transparency-scraper)** <!-- APIFY_AFFILIATE_ANCHOR: ?fpr=YOUR_ID -->:
    - `$0.002` per run start
    - `$0.95 / 1,000 ads` (Standard) -> `$0.65 / 1,000 ads` (Gold)
    - Optional `+$0.001 / landing page` only if you enable `ENRICH_LANDING_PAGES=true`

> **Example monthly cost on a paid Apify plan**: Monitoring 5 competitors daily (~30 runs/month) finding 15 genuinely new ads/day (~450 new ads/month) costs roughly **$0.49/month** (`30 × $0.002 + 450 × $0.00095`).

---

## Supported Webhook Channels

`scripts/run_monitor.py` automatically detects your chat platform from `WEBHOOK_URL` (or respects `WEBHOOK_PLATFORM`):

1. **Slack** (`https://hooks.slack.com/services/...`) — Native Block Kit cards with domain/format breakdown and clickable Google Ads Transparency links.
2. **Discord** (`https://discord.com/api/webhooks/...`) — Clean color-coded Embeds with structured fields.
3. **Feishu / Lark (飞书)** (`https://open.feishu.cn/open-apis/bot/v2/hook/...` or `open.larksuite.com`) — Native `interactive` cards (`wide_screen_mode: true`).
4. **DingTalk (钉钉)** (`https://oapi.dingtalk.com/robot/send?...`) — Native `markdown` digest cards.

### Security Built In
- Enforces **HTTPS-only** Webhook URLs and rejects loopback (`localhost`, `127.0.0.1`), private RFC-1918 networks, link-local metadata endpoints (`169.254.169.254`), and embedded URL credentials.
- Uses **zero third-party PyPI packages** — only Python's built-in standard library (`urllib`, `ssl`, `json`, `ipaddress`).
- Runs GitHub Actions with least-privilege `permissions: contents: read`.

---

## Try One-Click Public Task Presets First

Want to inspect live output in your browser before forking?
- [Google Ads Transparency by Domain](https://apify.com/kkhome/google-ads-transparency-scraper/google-ads-transparency-by-domain) <!-- APIFY_AFFILIATE_ANCHOR: ?fpr=YOUR_ID -->
- [Competitor YouTube & Video Ads Tracker](https://apify.com/kkhome/google-ads-transparency-scraper/google-ads-competitor-video-ads) <!-- APIFY_AFFILIATE_ANCHOR: ?fpr=YOUR_ID -->
- [EU DSA Impression Ranges Monitor](https://apify.com/kkhome/google-ads-transparency-scraper/google-ads-eu-dsa-monitor) <!-- APIFY_AFFILIATE_ANCHOR: ?fpr=YOUR_ID -->
- [Direct 64KB Landing-Page UTM & Pixel Audit](https://apify.com/kkhome/google-ads-transparency-scraper/google-ads-landing-page-utm-audit) <!-- APIFY_AFFILIATE_ANCHOR: ?fpr=YOUR_ID -->

---

## Local Testing & Unit Tests

```bash
# Dry-run locally without sending a webhook
APIFY_TOKEN="apify_api_..." COMPETITOR_DOMAINS="shopify.com" DRY_RUN=true python3 scripts/run_monitor.py

# Run offline unit tests (mocks Apify API & all 4 webhook platforms)
pytest -v tests/test_ads_action.py
```

---

## Disclosure & License

Released under the [MIT License](LICENSE). Built and maintained independently by **Noctua Data** (`kkhome`) using AI-assisted engineering. Reads strictly public EU DSA & global Google Ads Transparency disclosures without bypassing authentication or anti-bot gates. Not affiliated with Google LLC.
