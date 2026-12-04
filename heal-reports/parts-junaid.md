# junaidtech.pk parts scrape, 2026-12-04

Failed run: https://github.com/AzaanFaisal606/rigpk-backend/actions/runs/47329773467
Diagnosis run: https://github.com/AzaanFaisal606/rigpk-backend/actions/runs/47331240829

The retailer refused or rate-limited the scraper. Existing rows were kept. There is nothing to fix in the code; it clears when the retailer lets the scraper back in.

## What broke

```text
junaidtech.pk: run failed — blocked: HostBlocked: junaid: gpu: junaidtech.pk: /graphics-cards-gpu page 1 failed: RuntimeError: Failed to fetch https://www.junaidtech.pk/graphics-cards-gpu: HTTP 403; cpu: junaidtech.pk: /processors-cpu page 1 failed: RuntimeError: Failed to fetch https://www.junaidtech.pk/processors-cpu: HTTP 403; motherboard: www.junaidtech.pk returned 403 on 3 consecutive fetches — treating as a block, not as dead URLs; ram: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/ram-memory; ssd: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/solid-state-drives-ssd; hdd: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/hard-drives-hdd; psu: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/power-supplies-psu; case: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/pc-c …[truncated]
```

## Log lines

```text
Running: junaidtech.pk
  [junaid/GPU]
    INCOMPLETE: junaidtech.pk: /graphics-cards-gpu page 1 failed: RuntimeError: Failed to fetch https://www.junaidtech.pk/graphics-cards-gpu: HTTP 403
  [junaid/CPU]
    INCOMPLETE: junaidtech.pk: /processors-cpu page 1 failed: RuntimeError: Failed to fetch https://www.junaidtech.pk/processors-cpu: HTTP 403
  [junaid/MOTHERBOARD]
    INCOMPLETE: www.junaidtech.pk returned 403 on 3 consecutive fetches — treating as a block, not as dead URLs
  [junaid/RAM]
    INCOMPLETE: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/ram-memory
  [junaid/SSD]
    INCOMPLETE: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/solid-state-drives-ssd
  [junaid/HDD]
    INCOMPLETE: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/hard-drives-hdd
  [junaid/PSU]
    INCOMPLETE: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/power-supplies-psu
  [junaid/CASE]
    INCOMPLETE: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/pc-casings
  [junaid/COOLING]
    INCOMPLETE: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/cooling-solutions
  [junaid/MONITOR]
    INCOMPLETE: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/monitors-led-tv
  INCOMPLETE: HostBlocked: junaid: gpu: junaidtech.pk: /graphics-cards-gpu page 1 failed: RuntimeError: Failed to fetch https://www.junaidtech.pk/graphics-cards-gpu: HTTP 403; cpu: junaidtech.pk: /processors-cpu page 1 failed: RuntimeError: Failed to fetch https://www.junaidtech.pk/processors-cpu: HTTP 403; motherboard: www.junaidtech.pk returned 403 on 3 consecutive fetches — treating as a block, not as dead URLs; ram: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/ram-memory; ssd: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/solid-state-drives-ssd; hdd: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/hard-drives-hdd; psu: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/power-supplies-psu; case: www.junaidtech.pk is blocked for this run — skipped https://www.junaidtech.pk/pc-casings; cooling: www.junaid …[truncated]
  BLOCKED: junaidtech.pk stopped responding
  SKIP sweep for junaidtech.pk (everything) — keeping existing rows (marked stale)
DB: junaidtech.pk — 1775 unseen parts newly held (STALE)
DB: marked stale — zahcomputers.pk, junaidtech.pk
  junaidtech.pk                  1775
```
