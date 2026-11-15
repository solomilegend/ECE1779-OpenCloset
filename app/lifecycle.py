"""Clothing lifecycle: clean -> worn -> in_hamper -> washing -> clean.

    wear    clean|worn -> worn, or in_hamper once wears_since_wash reaches wear_threshold
            (items with no threshold, e.g. shoes and outerwear by default, never go to the hamper on their own)
    hamper  worn       -> in_hamper (manually, before the threshold or when there is none)
    wash    in_hamper  -> washing
    finish  washing    -> clean (wear count reset to 0)

Each transition locks the item row (SELECT ... FOR UPDATE), so two concurrent requests
for the same item (e.g. a double-click handled by two web replicas) apply one after the
other and the second sees the first's result. Wear and wash events are appended in the
same transaction, so the counters can always be rebuilt from the event tables.
An invalid transition raises InvalidTransition, which routes turn into HTTP 409.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Item, WashEvent, WearEvent

WEARABLE = ("clean", "worn")


class InvalidTransition(Exception):
    def __init__(self, item: Item, action: str):
        self.item = item
        self.action = action
        super().__init__(
            f"Can't {action} {item.name}: it is {item.state.replace('_', ' ')}."
        )


@dataclass(frozen=True)
class Result:
    item: Item
    to_hamper: bool = False  # the wear reached the threshold and moved the item to the hamper

    @property
    def message(self) -> str:
        if self.to_hamper:
            return (
                f"{self.item.name} reached {self.item.wear_threshold} "
                f"wear{'s' if self.item.wear_threshold != 1 else ''} and went to the hamper: "
                "time to wash it."
            )
        if self.item.wear_threshold is None:
            count = f"{self.item.wears_since_wash} since last wash"
        else:
            count = f"{self.item.wears_since_wash}/{self.item.wear_threshold}"
        return {
            "worn": f"Wore {self.item.name} ({count}).",
            "in_hamper": f"{self.item.name} is in the hamper.",
            "washing": f"{self.item.name} is in the wash.",
            "clean": f"{self.item.name} is clean.",
        }[self.item.state]


def is_wearable(item: Item) -> bool:
    return item.state in WEARABLE and (
        item.wear_threshold is None or item.wears_since_wash < item.wear_threshold
    )


def lock_item(db: Session, user_id: int, item_id: int) -> Item | None:
    """Load the user's item with a row lock held until the transaction ends."""
    return db.scalar(
        select(Item)
        .where(Item.item_id == item_id, Item.user_id == user_id)
        .with_for_update(of=Item)
        .execution_options(populate_existing=True)
    )


def wear(db: Session, item: Item, now: datetime | None = None) -> Result:
    if not is_wearable(item):
        raise InvalidTransition(item, "wear")
    item.wears_since_wash += 1
    item.last_worn_at = now or datetime.now(UTC)
    db.add(WearEvent(item_id=item.item_id, occurred_at=item.last_worn_at))
    if item.wear_threshold is not None and item.wears_since_wash >= item.wear_threshold:
        item.state = "in_hamper"
        return Result(item, to_hamper=True)
    item.state = "worn"
    return Result(item)


def to_hamper(db: Session, item: Item) -> Result:
    if item.state != "worn":
        raise InvalidTransition(item, "put in the hamper")
    item.state = "in_hamper"
    return Result(item)


def start_wash(db: Session, item: Item) -> Result:
    if item.state != "in_hamper":
        raise InvalidTransition(item, "wash")
    item.state = "washing"
    return Result(item)


def finish_wash(db: Session, item: Item) -> Result:
    if item.state != "washing":
        raise InvalidTransition(item, "finish washing")
    item.state = "clean"
    item.wears_since_wash = 0
    db.add(WashEvent(item_id=item.item_id))
    return Result(item)


ACTIONS = {"wear": wear, "hamper": to_hamper, "wash": start_wash, "finish": finish_wash}
