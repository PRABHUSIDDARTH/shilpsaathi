from fastapi.testclient import TestClient

from shilpsaathi.web.demo import create_demo_app


def test_demo_publishes_only_the_approved_revision(tmp_path):
    app = create_demo_app(tmp_path, "http://testserver")
    maker = TestClient(app)
    other_browser = TestClient(app)
    assert maker.get("/").status_code == other_browser.get("/").status_code == 200

    first = maker.post("/demo/draft").json()
    path = first["path"]
    assert first["version"] == 1 and first["price"] == 480
    for url in (path, f"{path}/audit", f"{path}/photo/1"):
        assert maker.get(url).status_code == 404

    assert other_browser.post("/demo/decision", json={"token": first["buttons"]["approve"]}).status_code == 409
    second = maker.post("/demo/decision", json={"token": first["buttons"]["edit"]}).json()
    assert second["path"] == path and second["version"] == 2 and second["price"] == 540
    assert maker.post("/demo/decision", json={"token": first["buttons"]["approve"]}).status_code == 409
    assert other_browser.get(path).status_code == 404

    approve = {"token": second["buttons"]["approve"]}
    expected = {"outcome": "published", "path": path}
    assert maker.post("/demo/decision", json=approve).json() == expected
    assert maker.post("/demo/decision", json=approve).json() == expected
    page = other_browser.get(path)
    assert page.status_code == 200 and "₹540" in page.text and "₹480" not in page.text
    assert other_browser.get(f"{path}/photo/1").headers["content-type"] == "image/jpeg"
    audit = other_browser.get(f"{path}/audit").text
    assert "Version 1 · edited" in audit and "Version 2 · committed" in audit

    third = maker.post("/demo/draft").json()
    rejected = maker.post("/demo/decision", json={"token": third["buttons"]["reject"]}).json()
    assert rejected["outcome"] == "rejected"
    assert other_browser.get(rejected["path"]).status_code == 404


def test_each_new_sample_has_its_own_assets_and_approved_price(tmp_path):
    client = TestClient(create_demo_app(tmp_path, "http://testserver"))
    for key, maker, initial_price, final_price in (
        ("saree", "Kavitha", 1100, 1160),
        ("pots", "Lakshmi", 270, 330),
    ):
        home = client.get("/", params={"product": key})
        assert f"Made by {maker}" in home.text
        assert client.get(f"/static/sample-{key}.mp3").headers["content-type"].startswith("audio/")
        first = client.post("/demo/draft", params={"product": key}).json()
        assert first["price"] == initial_price
        second = client.post("/demo/decision", json={"token": first["buttons"]["edit"]}).json()
        assert second["path"] == first["path"] and second["price"] == final_price
        published = client.post("/demo/decision", json={"token": second["buttons"]["approve"]}).json()
        listing = client.get(published["path"])
        assert maker in listing.text and f"₹{final_price}" in listing.text
        assert client.get(f"{published['path']}/photo/1").headers["content-type"] == "image/jpeg"

    assert client.get("/?product=unknown").status_code == 404
    assert client.post("/demo/draft?product=unknown").status_code == 404
