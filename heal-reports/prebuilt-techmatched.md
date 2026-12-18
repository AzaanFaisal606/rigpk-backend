# techmatched.pk prebuilts scrape, 2026-12-18

Failed run: https://github.com/AzaanFaisal606/rigpk-backend/actions/runs/50214282220
Diagnosis run: https://github.com/AzaanFaisal606/rigpk-backend/actions/runs/50215132726

The retailer refused or rate-limited the scraper. Existing rows were kept. There is nothing to fix in the code; it clears when the retailer lets the scraper back in.

## What broke

```text
techmatched.pk: run failed — blocked: ScrapeIncomplete: techmatched.pk: https://techmatched.pk/product-category/gaming-pc-prices-in-pakistan/: Failed to fetch https://techmatched.pk/product-category/gaming-pc-prices-in-pakistan/: HTTP 403; https://techmatched.pk/product-category/gaming-value-builds/: Failed to fetch https://techmatched.pk/product-category/gaming-value-builds/: HTTP 403; https://techmatched.pk/product-category/professional-value-builds/: techmatched.pk returned 403 on 3 consecutive fetches — treating as a block, not as dead URLs (+1 more)
```

## Log lines

```text
  [techmatched.pk] WARNING: Failed to fetch https://techmatched.pk/product-category/gaming-pc-prices-in-pakistan/: HTTP 403
  [techmatched.pk] WARNING: Failed to fetch https://techmatched.pk/product-category/gaming-value-builds/: HTTP 403
  [techmatched.pk] WARNING: techmatched.pk returned 403 on 3 consecutive fetches — treating as a block, not as dead URLs
  [techmatched.pk] WARNING: techmatched.pk is blocked for this run — skipped https://techmatched.pk/product-category/ai-builds/
  INCOMPLETE: ScrapeIncomplete: techmatched.pk: https://techmatched.pk/product-category/gaming-pc-prices-in-pakistan/: Failed to fetch https://techmatched.pk/product-category/gaming-pc-prices-in-pakistan/: HTTP 403; https://techmatched.pk/product-category/gaming-value-builds/: Failed to fetch https://techmatched.pk/product-category/gaming-value-builds/: HTTP 403; https://techmatched.pk/product-category/professional-value-builds/: techmatched.pk returned 403 on 3 consecutive fetches — treating as a block, not as dead URLs (+1 more) — keeping 0 product(s) collected before the fault
  BLOCKED: techmatched.pk stopped responding
  SKIP sweep for techmatched.pk (everything) — keeping existing rows (marked stale)
  => techmatched.pk: 94 unseen prebuilts newly held (STALE)
  techmatched.pk                 94
```
