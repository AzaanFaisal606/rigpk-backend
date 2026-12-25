"""The 12 builds: what each one has to reach. Scores are in scores.json."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Tier:
    key: str
    group: str                  # tiers only have to step up inside one group
    level: str
    target: str
    gpu: float                  # GPU score at this resolution; AI speed (GB/s) for AI builds
    vram: int
    cpu: float                  # gaming score; multi-core score for AI builds
    ram: int
    ssd: int                    # GB as printed on the box: a 500GB drive passes as 512GB

    @property
    def name(self) -> str:
        return f"{self.group} {self.level}"

    @property
    def is_ai(self) -> bool:
        return self.group == "AI"


TIERS = (
    Tier("1080p-low",    "1080p", "Low",    "60 fps, high to max settings", 30, 8, 45, 16, 500),
    Tier("1080p-medium", "1080p", "Medium", "85 fps, max settings",         42, 8, 47, 32, 1000),
    Tier("1080p-high",   "1080p", "High",   "115+ fps, max settings",       55, 12, 72, 32, 1000),
    Tier("1440p-low",    "1440p", "Low",    "65 fps, max settings",         38, 12, 47, 16, 500),
    Tier("1440p-medium", "1440p", "Medium", "85 fps, max settings",         50, 12, 65, 32, 1000),
    Tier("1440p-high",   "1440p", "High",   "110+ fps, max settings",       65, 16, 72, 32, 1000),
    Tier("4k-low",       "4K",    "Low",    "55 fps, max settings",         50, 16, 65, 16, 500),
    Tier("4k-medium",    "4K",    "Medium", "70 fps, max settings",         62, 16, 72, 32, 1000),
    Tier("4k-high",      "4K",    "High",   "90+ fps, max settings",        84, 24, 85, 32, 2000),
    Tier("ai-low",       "AI",    "Low",    "run small local models",       400, 16, 38, 32, 1000),
    Tier("ai-medium",    "AI",    "Medium", "the same models, twice as fast", 800, 16, 45, 64, 2000),
    Tier("ai-high",      "AI",    "High",   "larger models, 32GB of VRAM",  1000, 32, 70, 64, 2000),
)
BY_KEY = {t.key: t for t in TIERS}
GROUPS = tuple(dict.fromkeys(t.group for t in TIERS))

# GPU score column per group
GPU_SCORE = {"1080p": "score_1080", "1440p": "score_1440", "4K": "score_4k", "AI": "ai_speed"}

SLOTS = ("cpu", "gpu", "motherboard", "ram", "ssd", "psu", "case", "cooling")

# Steps between neighbouring tiers of a group
MIN_GPU_STEP = 1.20
MIN_AI_STEP = 1.50
MIN_PRICE_STEP = 1.15

MAX_STORES = 4
MAX_OPTIONAL_SWAPS = 2


def in_group(group: str) -> list[Tier]:
    return [t for t in TIERS if t.group == group]


def ssd_label(gb: int) -> str:
    return {500: "512GB"}.get(gb, f"{gb // 1000}TB" if gb >= 1000 else f"{gb}GB")


def tiers_table() -> str:
    """The floors as text for the prompt, so it can't drift from what is checked."""
    out = ["| key | target | GPU score at that resolution | VRAM | CPU gaming | RAM | SSD |",
           "|---|---|---|---|---|---|---|"]
    out += [f"| {t.key} | {t.target} | {t.gpu:g} | {t.vram}GB | {t.cpu:g} | {t.ram}GB | {ssd_label(t.ssd)} |"
            for t in TIERS if not t.is_ai]
    out += ["", "| key | target | AI speed (GB/s) | VRAM | CPU multi-core | RAM | SSD |",
            "|---|---|---|---|---|---|---|"]
    out += [f"| {t.key} | {t.target} | {t.gpu:g} | {t.vram}GB | {t.cpu:g} | {t.ram}GB | {ssd_label(t.ssd)} |"
            for t in TIERS if t.is_ai]
    return "\n".join(out)
