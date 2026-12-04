# zahcomputers.pk parts scrape, 2026-12-04

Failed run: https://github.com/AzaanFaisal606/rigpk-backend/actions/runs/47329773467
Diagnosis run: https://github.com/AzaanFaisal606/rigpk-backend/actions/runs/47331240829

The retailer refused or rate-limited the scraper. Existing rows were kept. There is nothing to fix in the code; it clears when the retailer lets the scraper back in.

## What broke

```text
zahcomputers.pk: run failed — blocked: ScrapeIncomplete: zah: gpu: zahcomputers.pk: 3 consecutive page failures at page 3; cpu: zahcomputers.pk: 3 consecutive page failures at page 3; motherboard: zahcomputers.pk: 3 consecutive page failures at page 3; ram: zahcomputers.pk: 3 consecutive page failures at page 3; ssd: zahcomputers.pk: 3 consecutive page failures at page 3; psu: zahcomputers.pk: 3 consecutive page failures at page 3; case: zahcomputers.pk: 3 consecutive page failures at page 3; cooling: zahcomputers.pk: 3 consecutive page failures at page 3; monitor: zahcomputers.pk: 3 consecutive page failures at page 3
```

## Log lines

```text
Running: zahcomputers.pk
  [zah/GPU]
    INCOMPLETE: zahcomputers.pk: 3 consecutive page failures at page 3
  [zah/CPU]
    INCOMPLETE: zahcomputers.pk: 3 consecutive page failures at page 3
  [zah/MOTHERBOARD]
    INCOMPLETE: zahcomputers.pk: 3 consecutive page failures at page 3
  [zah/RAM]
    INCOMPLETE: zahcomputers.pk: 3 consecutive page failures at page 3
  [zah/SSD]
    INCOMPLETE: zahcomputers.pk: 3 consecutive page failures at page 3
  [zah/PSU]
    INCOMPLETE: zahcomputers.pk: 3 consecutive page failures at page 3
  [zah/CASE]
    INCOMPLETE: zahcomputers.pk: 3 consecutive page failures at page 3
  [zah/COOLING]
    INCOMPLETE: zahcomputers.pk: 3 consecutive page failures at page 3
  [zah/MONITOR]
    INCOMPLETE: zahcomputers.pk: 3 consecutive page failures at page 3
  INCOMPLETE: ScrapeIncomplete: zah: gpu: zahcomputers.pk: 3 consecutive page failures at page 3; cpu: zahcomputers.pk: 3 consecutive page failures at page 3; motherboard: zahcomputers.pk: 3 consecutive page failures at page 3; ram: zahcomputers.pk: 3 consecutive page failures at page 3; ssd: zahcomputers.pk: 3 consecutive page failures at page 3; psu: zahcomputers.pk: 3 consecutive page failures at page 3; case: zahcomputers.pk: 3 consecutive page failures at page 3; cooling: zahcomputers.pk: 3 consecutive page failures at page 3; monitor: zahcomputers.pk: 3 consecutive page failures at page 3 — keeping 0 product(s) collected before the fault
  BLOCKED: zahcomputers.pk stopped responding
  SKIP sweep for zahcomputers.pk (everything) — keeping existing rows (marked stale)
DB: zahcomputers.pk — 1420 unseen parts newly held (STALE)
DB: marked stale — zahcomputers.pk, junaidtech.pk
  zahcomputers.pk                1420
```
