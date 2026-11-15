from tests.conftest import register
from tests.test_items import add_item, item_id_from, scalar


def act(client, item_id, action, **data):
    return client.post(f"/items/{item_id}/lifecycle/{action}", data=data)


def state(item_id):
    return scalar(f"SELECT state || ':' || wears_since_wash FROM items WHERE item_id = {item_id}")


def test_wear_counts_up_and_records_events(logged_in):
    item_id = item_id_from(add_item(logged_in, category="jeans", name="Jeans"))  # threshold 4
    r = act(logged_in, item_id, "wear")
    assert r.status_code == 200 and "Wore Jeans (1/4)" in r.text
    act(logged_in, item_id, "wear")
    assert state(item_id) == "worn:2"
    assert scalar("SELECT count(*) FROM wear_events") == 2
    assert scalar("SELECT last_worn_at IS NOT NULL FROM items") is True


def test_reaching_threshold_moves_to_hamper_with_notice(logged_in):
    item_id = item_id_from(add_item(logged_in, category="t_shirt", name="Tee"))  # threshold 1
    r = act(logged_in, item_id, "wear")
    assert state(item_id) == "in_hamper:1"
    assert "went to the hamper" in r.text


def test_full_wash_cycle_resets_count(logged_in):
    item_id = item_id_from(add_item(logged_in, category="jeans"))
    act(logged_in, item_id, "wear")
    act(logged_in, item_id, "hamper")
    assert state(item_id) == "in_hamper:1"
    act(logged_in, item_id, "wash")
    assert state(item_id) == "washing:1"
    act(logged_in, item_id, "finish")
    assert state(item_id) == "clean:0"
    assert scalar("SELECT count(*) FROM wash_events") == 1


def test_invalid_transitions_return_409_and_change_nothing(logged_in):
    item_id = item_id_from(add_item(logged_in, category="jeans"))
    assert act(logged_in, item_id, "wash").status_code == 409  # clean can't be washed
    assert act(logged_in, item_id, "hamper").status_code == 409  # only worn items
    assert act(logged_in, item_id, "finish").status_code == 409
    act(logged_in, item_id, "wear")
    act(logged_in, item_id, "hamper")
    r = act(logged_in, item_id, "wear", next="/items")
    assert r.status_code == 409 and "in hamper" in r.text
    assert state(item_id) == "in_hamper:1"
    assert scalar("SELECT count(*) FROM wear_events") == 1


def test_cannot_touch_another_users_item(client):
    register(client, "a@example.com")
    item_id = item_id_from(add_item(client))
    client.post("/logout")
    register(client, "b@example.com")
    assert act(client, item_id, "wear").status_code == 404
    assert state(item_id) == "clean:0"


def test_next_redirect_stays_on_site(logged_in):
    item_id = item_id_from(add_item(logged_in, category="jeans"))
    r = act(logged_in, item_id, "wear", next="//evil.example/x")
    assert str(r.url).endswith(f"/items/{item_id}")
    r = act(logged_in, item_id, "wear", next="/laundry")
    assert str(r.url).endswith("/laundry")


def test_laundry_bulk_wash_and_finish(logged_in):
    a = item_id_from(add_item(logged_in, category="t_shirt", name="Tee A"))
    b = item_id_from(add_item(logged_in, category="t_shirt", name="Tee B"))
    c = item_id_from(add_item(logged_in, category="jeans", name="Jeans"))
    act(logged_in, a, "wear")
    act(logged_in, b, "wear")
    act(logged_in, c, "wear")  # worn, not in the hamper

    page = logged_in.get("/laundry")
    assert "Hamper (2)" in page.text and "Tee A" in page.text and "Jeans" not in page.text

    assert "Started a wash with 2 items" in logged_in.post("/laundry/wash").text
    assert scalar("SELECT count(*) FROM items WHERE state = 'washing'") == 2
    assert "2 items are clean again" in logged_in.post("/laundry/finish").text
    assert scalar("SELECT count(*) FROM items WHERE state = 'clean' AND wears_since_wash = 0") == 2
    assert state(c) == "worn:1"


def test_shoes_default_to_no_threshold_and_never_auto_hamper(logged_in):
    item_id = item_id_from(add_item(logged_in, category="shoes", name="Sneakers"))
    assert scalar(f"SELECT wear_threshold IS NULL FROM items WHERE item_id = {item_id}") is True
    for _ in range(30):
        r = act(logged_in, item_id, "wear")
    assert r.status_code == 200 and "Wore Sneakers (30 since last wash)" in r.text
    assert state(item_id) == "worn:30"
    assert "you decide when to wash" in logged_in.get(f"/items/{item_id}").text

    # The user puts them in the hamper when they decide; the wash cycle is unchanged.
    act(logged_in, item_id, "hamper")
    act(logged_in, item_id, "wash")
    act(logged_in, item_id, "finish")
    assert state(item_id) == "clean:0"


def test_shoes_threshold_can_be_typed_and_cleared(logged_in):
    item_id = item_id_from(add_item(logged_in, category="boots", name="Boots", wear_threshold="2"))
    assert scalar("SELECT wear_threshold FROM items") == 2
    act(logged_in, item_id, "wear")
    assert "went to the hamper" in act(logged_in, item_id, "wear").text

    edit = logged_in.get(f"/items/{item_id}/edit").text
    assert 'name="wear_threshold" value="2"' in edit
    fields = {"name": "Boots", "category": "boots", "colour": "", "material": "", "wear_threshold": ""}
    logged_in.post(f"/items/{item_id}", data=fields)
    assert scalar("SELECT wear_threshold IS NULL FROM items") is True
    assert 'name="wear_threshold" value=""' in logged_in.get(f"/items/{item_id}/edit").text


def test_outerwear_defaults_to_no_threshold(logged_in):
    jacket = item_id_from(add_item(logged_in, category="jacket", name="Rain jacket"))
    coat = item_id_from(add_item(logged_in, category="coat", name="Wool coat"))
    assert scalar("SELECT count(*) FROM items WHERE wear_threshold IS NULL") == 2
    for _ in range(20):
        act(logged_in, jacket, "wear")
        act(logged_in, coat, "wear")
    assert (state(jacket), state(coat)) == ("worn:20", "worn:20")
    form = logged_in.get("/items/new").text
    assert "Jacket (wash when you choose)" in form and "Coat (wash when you choose)" in form
