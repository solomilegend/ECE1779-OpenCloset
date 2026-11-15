import io

from PIL import Image
from sqlalchemy import text

from app import queues, worker
from app.db import _session_factory, get_engine
from tests.conftest import make_image
from tests.test_engine import dress
from tests.test_items import add_item, scalar


def png_cutout(data: bytes) -> bytes:
    """Stand-in for rembg: returns an RGBA PNG of the same size."""
    img = Image.open(io.BytesIO(data)).convert("RGBA")
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def broken(data: bytes) -> bytes:
    raise RuntimeError("model crashed")


def test_photo_job_produces_cutout(logged_in):
    add_item(logged_in, photo=make_image(400, 300))
    assert worker.run_once(png_cutout) is True
    assert scalar("SELECT status FROM photos") == "done"
    assert scalar("SELECT attempts FROM photos") == 1

    photo_id = scalar("SELECT photo_id FROM photos")
    r = logged_in.get(f"/photos/{photo_id}")
    assert r.headers["content-type"] == "image/png"
    status = logged_in.get(f"/photos/{photo_id}/status")
    assert "variant=cutout" in status.text and "hx-trigger" not in status.text

    assert worker.run_once(png_cutout) is False  # queue empty


def test_failed_photo_is_retried_then_marked_failed(logged_in):
    add_item(logged_in, photo=make_image(100, 100))
    worker.run_once(broken)
    assert scalar("SELECT status || ':' || attempts FROM photos") == "queued:1"
    worker.run_once(broken)
    worker.run_once(broken)
    assert scalar("SELECT status || ':' || attempts FROM photos") == "failed:3"
    assert worker.run_once(broken) is False
    photo_id = scalar("SELECT photo_id FROM photos")
    assert "Background removal failed" in logged_in.get(f"/photos/{photo_id}/status").text


def test_skip_locked_gives_concurrent_workers_different_jobs(logged_in):
    add_item(logged_in, name="A", photo=make_image(50, 50))
    add_item(logged_in, name="B", photo=make_image(50, 50))
    first = scalar("SELECT min(photo_id) FROM photos")

    # Another worker is in the middle of claiming the oldest photo (row locked).
    with get_engine().connect() as other:
        other.begin()
        other.execute(text(f"SELECT 1 FROM photos WHERE photo_id = {first} FOR UPDATE"))
        with _session_factory()() as db:
            photo_id, _ = queues.claim_photo(db)
        assert photo_id != first
        other.rollback()


def test_stale_processing_job_is_reclaimed(logged_in):
    add_item(logged_in, photo=make_image(50, 50))
    with get_engine().begin() as conn:  # a worker claimed it 10 minutes ago and died
        conn.execute(text("UPDATE photos SET status = 'processing', attempts = 1, "
                          "claimed_at = now() - interval '10 minutes'"))
    assert worker.run_once(png_cutout) is True
    assert scalar("SELECT status || ':' || attempts FROM photos") == "done:2"


def test_recent_processing_job_is_not_reclaimed(logged_in):
    add_item(logged_in, photo=make_image(50, 50))
    with get_engine().begin() as conn:
        conn.execute(text("UPDATE photos SET status = 'processing', claimed_at = now()"))
    assert worker.run_once(png_cutout) is False


def test_pending_outfit_is_generated_by_worker(logged_in):
    dress(logged_in)
    with get_engine().begin() as conn:  # what the daily run will enqueue
        conn.execute(text("INSERT INTO outfits (user_id, date) "
                          "SELECT user_id, current_date FROM users"))
    assert worker.run_once(png_cutout) is True
    assert scalar("SELECT status || ':' || source FROM outfits") == "done:fallback"
    assert scalar("SELECT count(*) FROM outfit_items") == 3


def test_web_does_not_take_an_outfit_the_worker_is_generating(logged_in):
    dress(logged_in)
    with get_engine().begin() as conn:
        conn.execute(text("INSERT INTO outfits (user_id, date, status, claimed_at) "
                          "SELECT user_id, (now() AT TIME ZONE 'America/Toronto')::date, "
                          "'processing', now() FROM users"))
    r = logged_in.post("/outfit")
    assert "being prepared" in r.text
    assert scalar("SELECT status FROM outfits") == "processing"
