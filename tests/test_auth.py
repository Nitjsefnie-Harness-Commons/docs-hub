import getpass

from fastapi.testclient import TestClient

from backend import add_user, auth
from backend.app import app


def test_a_user_added_on_the_command_line_can_sign_in(monkeypatch, capsys):
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: "hunter2")
    assert [add_user.main(["7"]), add_user.main(["7"])] == [0, 1]
    assert "user 7 exists already" in capsys.readouterr().err
    signed_in = TestClient(app).post(
        "/login", data={"user_id": "7", "password": "hunter2"}, follow_redirects=False)
    assert signed_in.status_code == 303
    answers = iter(["hunter2", "hunter3", ""])
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: next(answers))
    assert [add_user.main(["8"]), add_user.main(["8"])] == [1, 1]


def test_the_sign_in_page_carries_the_host_it_is_opened_under():
    page = TestClient(app, base_url="http://hub.example:81").get("/login").text
    assert "<h1>hub.example:81</h1>" in page


def test_set_then_verify_roundtrip():
    config = {}
    auth.set_web_password(config, "hunter2")
    assert auth.has_web_password(config)
    assert auth.verify_web_password(config, "hunter2")
    assert not auth.verify_web_password(config, "wrong")


def test_verify_missing_hash_is_false():
    assert not auth.verify_web_password({}, "anything")
