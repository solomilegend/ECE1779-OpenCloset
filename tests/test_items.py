import io
import re

from PIL import Image
from sqlalchemy import text

from app.db import get_engine
from tests.conftest import make_image, register


def add_item(client, photo: bytes | None = None, **fields):
    data = {"name": "Navy coat", "category": "coat", "colour": "navy", "material": "wool", **fields}
    files = {"photo": ("coat.png", photo, "image/png")} if photo is not None else None
    return client.post("/items", data=data, files=files)


def item_id_from(response) -> int:
    return int(re.search(r"/items/(\d+)$", str(response.url)).group(1))


def scalar(sql: str):
    with get_engine().connect() as conn:
        return conn.scalar(text(sql))


def test_create_item_uses_category_default_threshold(logged_in):
    r = add_item(logged_in, category="jeans", name="Blue jeans")
    assert r.status_code == 200
    assert "Blue jeans" in r.text
    assert scalar("SELECT wear_threshold FROM items") == 4
    assert scalar("SELECT state FROM items") == "clean"


def test_custom_threshold_and_validation(logged_in):
    assert add_item(logged_in, wear_threshold="7").status_code == 200
    assert scalar("SELECT wear_threshold FROM items") == 7
    assert add_item(logged_in, wear_threshold="0").status_code == 400
    assert add_item(logged_in, wear_threshold="abc").status_code == 400
    assert add_item(logged_in, category="cape").status_code == 400
    assert add_item(logged_in, name="  ").status_code == 400
    assert scalar("SELECT count(*) FROM items") == 1


def test_photo_is_resized_and_queued(logged_in):
    r = add_item(logged_in, photo=make_image(1600, 1200))
    assert r.status_code == 200
    assert "Removing background" in r.text
    assert scalar("SELECT status FROM photos") == "queued"

    photo_id = scalar("SELECT photo_id FROM items")
    img = logged_in.get(f"/photos/{photo_id}")
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(img.content)).size == (800, 600)


def test_transparent_png_is_flattened(logged_in):
    add_item(logged_in, photo=make_image(300, 300, mode="RGBA"))
    photo_id = scalar("SELECT photo_id FROM items")
    img = Image.open(io.BytesIO(logged_in.get(f"/photos/{photo_id}").content))
    assert img.mode == "RGB" and img.size == (300, 300)


def test_non_image_upload_is_rejected(logged_in):
    r = add_item(logged_in, photo=b"definitely not an image")
    assert r.status_code == 400
    assert "not a photo" in r.text
    assert scalar("SELECT count(*) FROM items") == 0


def test_edit_and_replace_photo_drops_old_photo(logged_in):
    item_id = item_id_from(add_item(logged_in, photo=make_image(200, 200)))
    old_photo = scalar("SELECT photo_id FROM items")

    r = logged_in.post(
        f"/items/{item_id}",
        data={"name": "Grey coat", "category": "coat", "colour": "grey", "material": "wool", "wear_threshold": "12"},
        files={"photo": ("new.png", make_image(100, 100), "image/png")},
    )
    assert r.status_code == 200 and "Grey coat" in r.text
    assert scalar("SELECT count(*) FROM photos") == 1
    assert scalar("SELECT photo_id FROM items") != old_photo
    assert scalar("SELECT wear_threshold FROM items") == 12


def test_edit_without_new_photo_keeps_photo(logged_in):
    item_id = item_id_from(add_item(logged_in, photo=make_image(200, 200)))
    photo_id = scalar("SELECT photo_id FROM items")
    logged_in.post(f"/items/{item_id}", data={"name": "Renamed", "category": "coat"})
    assert scalar("SELECT photo_id FROM items") == photo_id


def test_delete_removes_item_and_photo(logged_in):
    item_id = item_id_from(add_item(logged_in, photo=make_image(200, 200)))
    r = logged_in.post(f"/items/{item_id}/delete")
    assert r.status_code == 200 and r.url.path == "/items"
    assert scalar("SELECT count(*) FROM items") == 0
    assert scalar("SELECT count(*) FROM photos") == 0


def test_list_and_filter(logged_in):
    add_item(logged_in, name="Coat A", category="coat")
    add_item(logged_in, name="Jeans B", category="jeans")
    assert "Coat A" in logged_in.get("/items").text
    filtered = logged_in.get("/items?category=jeans").text
    assert "Jeans B" in filtered and "Coat A" not in filtered


def test_users_cannot_see_each_others_items_or_photos(client):
    register(client, "alice@example.com")
    item_id = item_id_from(add_item(client, name="Alice coat", photo=make_image(100, 100)))
    photo_id = scalar("SELECT photo_id FROM items")
    client.post("/logout")

    register(client, "bob@example.com")
    assert "Alice coat" not in client.get("/items").text
    assert client.get(f"/items/{item_id}").status_code == 404
    assert client.get(f"/items/{item_id}/edit").status_code == 404
    assert client.post(f"/items/{item_id}", data={"name": "x", "category": "coat"}).status_code == 404
    assert client.post(f"/items/{item_id}/delete").status_code == 404
    assert client.get(f"/photos/{photo_id}").status_code == 404
    assert client.get(f"/photos/{photo_id}/status").status_code == 404
    assert scalar("SELECT name FROM items") == "Alice coat"


def test_photo_status_fragment_and_cutout(logged_in):
    add_item(logged_in, photo=make_image(100, 100))
    photo_id = scalar("SELECT photo_id FROM items")
    assert 'hx-trigger="every 3s"' in logged_in.get(f"/photos/{photo_id}/status").text
    assert logged_in.get(f"/photos/{photo_id}?variant=cutout").status_code == 404

    # Simulate the worker finishing the cutout.
    with get_engine().begin() as conn:
        conn.execute(
            text("UPDATE photos SET status = 'done', cutout = :c"),
            {"c": make_image(100, 100, mode="RGBA")},
        )
    fragment = logged_in.get(f"/photos/{photo_id}/status").text
    assert "hx-trigger" not in fragment and "variant=cutout" in fragment
    cutout = logged_in.get(f"/photos/{photo_id}?variant=cutout")
    assert cutout.headers["content-type"] == "image/png"


def test_healthz(client):
    assert client.get("/healthz").json() == {"status": "ok"}
