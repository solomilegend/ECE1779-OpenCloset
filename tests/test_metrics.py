from prometheus_client import CollectorRegistry, generate_latest

from app.db import get_engine
from app.metrics import DatabaseCollector
from tests.conftest import make_image
from tests.test_items import add_item, item_id_from


def samples(collector):
    registry = CollectorRegistry()
    registry.register(collector)
    return {
        (s.name, tuple(sorted(s.labels.items()))): s.value
        for family in registry.collect()
        for s in family.samples
    }


def test_requests_are_labelled_by_route_template(logged_in):
    item_id = item_id_from(add_item(logged_in))
    logged_in.get(f"/items/{item_id}")
    logged_in.get("/no/such/page")
    text = generate_latest().decode()
    assert 'route="/items/{item_id}"' in text
    assert f'route="/items/{item_id}"' not in text
    assert 'route="unmatched"' in text


def test_database_gauges(logged_in):
    add_item(logged_in, photo=make_image(50, 50))
    values = samples(DatabaseCollector(get_engine, 5 * 1024**3))
    assert values[("opencloset_database_up", ())] == 1
    assert values[("opencloset_queue_jobs", (("queue", "photos"), ("status", "queued")))] == 1
    assert values[("opencloset_queue_jobs", (("queue", "outfits"), ("status", "pending")))] == 0
    assert values[("opencloset_outfits_last_24h", (("source", "fallback"),))] == 0
    assert values[("opencloset_database_size_bytes", ())] > 0
    assert values[("opencloset_database_volume_bytes", ())] == 5 * 1024**3


def test_database_down_does_not_break_the_scrape():
    def broken_engine():
        raise RuntimeError("no database")

    values = samples(DatabaseCollector(broken_engine, 123))
    assert values[("opencloset_database_up", ())] == 0
    assert values[("opencloset_database_volume_bytes", ())] == 123
