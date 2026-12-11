# czone.com.pk parts scrape, 2026-12-11

Failed run: https://github.com/AzaanFaisal606/rigpk-backend/actions/runs/48784742551
Diagnosis run: https://github.com/AzaanFaisal606/rigpk-backend/actions/runs/48786308510

The retailer refused or rate-limited the scraper. Existing rows were kept. There is nothing to fix in the code; it clears when the retailer lets the scraper back in.

## What broke

```text
czone.com.pk: run failed — blocked: HostBlocked: czone: gpu: czone.com.pk: /graphic-cards-pakistan-ppt.154.aspx page 1 failed: RuntimeError: Failed to fetch https://www.czone.com.pk/graphic-cards-pakistan-ppt.154.aspx: HTTP 403; cpu: czone.com.pk: /processors-pakistan-ppt.85.aspx page 1 failed: RuntimeError: Failed to fetch https://www.czone.com.pk/processors-pakistan-ppt.85.aspx: HTTP 403; motherboard: www.czone.com.pk returned 403 on 3 consecutive fetches — treating as a block, not as dead URLs; ram: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/memory-module-ram-pakistan-ppt.127.aspx; ssd: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/solid-state-drives-ssd-pakistan-ppt.263.aspx; hdd: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/hard-drives-pakistan-ppt.93.aspx; psu: www.czone.com.pk is blocked for this run — skipped https://www. …[truncated]
```

## Log lines

```text
Running: czone.com.pk
  [czone/GPU]
    INCOMPLETE: czone.com.pk: /graphic-cards-pakistan-ppt.154.aspx page 1 failed: RuntimeError: Failed to fetch https://www.czone.com.pk/graphic-cards-pakistan-ppt.154.aspx: HTTP 403
  [czone/CPU]
    INCOMPLETE: czone.com.pk: /processors-pakistan-ppt.85.aspx page 1 failed: RuntimeError: Failed to fetch https://www.czone.com.pk/processors-pakistan-ppt.85.aspx: HTTP 403
  [czone/MOTHERBOARD]
    INCOMPLETE: www.czone.com.pk returned 403 on 3 consecutive fetches — treating as a block, not as dead URLs
  [czone/RAM]
    INCOMPLETE: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/memory-module-ram-pakistan-ppt.127.aspx
  [czone/SSD]
    INCOMPLETE: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/solid-state-drives-ssd-pakistan-ppt.263.aspx
  [czone/HDD]
    INCOMPLETE: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/hard-drives-pakistan-ppt.93.aspx
  [czone/PSU]
    INCOMPLETE: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/power-supply-pakistan-ppt.183.aspx
  [czone/CASE]
    INCOMPLETE: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/casing-pakistan-ppt.168.aspx
  [czone/COOLING]
    INCOMPLETE: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/cooling-solutions-pakistan-ppt.141.aspx
  [czone/MONITOR]
    INCOMPLETE: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/lcd-led-monitors-pakistan-ppt.108.aspx
  INCOMPLETE: HostBlocked: czone: gpu: czone.com.pk: /graphic-cards-pakistan-ppt.154.aspx page 1 failed: RuntimeError: Failed to fetch https://www.czone.com.pk/graphic-cards-pakistan-ppt.154.aspx: HTTP 403; cpu: czone.com.pk: /processors-pakistan-ppt.85.aspx page 1 failed: RuntimeError: Failed to fetch https://www.czone.com.pk/processors-pakistan-ppt.85.aspx: HTTP 403; motherboard: www.czone.com.pk returned 403 on 3 consecutive fetches — treating as a block, not as dead URLs; ram: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/memory-module-ram-pakistan-ppt.127.aspx; ssd: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/solid-state-drives-ssd-pakistan-ppt.263.aspx; hdd: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/hard-drives-pakistan-ppt.93.aspx; psu: www.czone.com.pk is blocked for this run — skipped https://www.czone.com.pk/power-supply- …[truncated]
  BLOCKED: czone.com.pk stopped responding
  SKIP sweep for czone.com.pk (everything) — keeping existing rows (marked stale)
DB: czone.com.pk — 431 unseen parts newly held (STALE)
DB: marked stale — czone.com.pk, zahcomputers.pk, junaidtech.pk
  czone.com.pk                   431
```
