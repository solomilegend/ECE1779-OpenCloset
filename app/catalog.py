"""Fixed vocabularies: garment categories, item states and job statuses."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Category:
    key: str
    label: str
    slot: str  # which part of an outfit it fills: top, bottom, shoes, outerwear
    # Wears before it should be washed; None = never automatically (the user decides).
    default_threshold: int | None


CATEGORIES: dict[str, Category] = {
    c.key: c
    for c in [
        Category("t_shirt", "T-shirt", "top", 1),
        Category("shirt", "Shirt", "top", 2),
        Category("sweater", "Sweater", "top", 4),
        Category("hoodie", "Hoodie", "top", 4),
        Category("jeans", "Jeans", "bottom", 4),
        Category("trousers", "Trousers", "bottom", 3),
        Category("shorts", "Shorts", "bottom", 2),
        Category("skirt", "Skirt", "bottom", 3),
        Category("shoes", "Shoes", "shoes", None),
        Category("boots", "Boots", "shoes", None),
        Category("jacket", "Jacket", "outerwear", None),
        Category("coat", "Coat", "outerwear", None),
    ]
}

SLOTS = ("top", "bottom", "shoes", "outerwear")

ITEM_STATES = ("clean", "worn", "in_hamper", "washing")
JOB_STATUSES = ("queued", "processing", "done", "failed")
OUTFIT_STATUSES = ("pending", "processing", "done", "failed")
OUTFIT_SOURCES = ("gemini", "fallback")

MAX_THRESHOLD = 50
