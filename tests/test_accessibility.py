import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import app

_PUBLIC = Path(__file__).resolve().parent.parent / "public"
_SCRIPT = (_PUBLIC / "app.js").read_text(encoding="utf-8")
_STYLES = (_PUBLIC / "styles.css").read_text(encoding="utf-8")


@pytest.mark.parametrize("label, name", [("User ID", "user_id"), ("Password", "password")])
def test_login_labels_name_their_inputs(label: str, name: str) -> None:
    response = TestClient(app).get("/login")
    assert response.status_code == 200
    forms = re.findall(r"<form\b[^>]*>(.*?)</form>", response.text, re.S)
    assert len(forms) == 1
    labels = re.findall(rf"<label\b([^>]*)>\s*{label}\s*</label>", forms[0])
    assert len(labels) == 1
    target = re.search(r'\sfor="([^"]+)"', labels[0])
    assert target is not None, f"{label} label needs a non-empty for attribute"
    inputs = re.findall(rf'<input\b[^>]*\sname="{name}"[^>]*>', forms[0])
    assert len(inputs) == 1
    input_id = re.search(r'\sid="([^"]+)"', inputs[0])
    assert input_id is not None, f"{label} input needs a non-empty id"
    assert target[1] == input_id[1]


def test_index_sort_buttons_inherit_the_heading_style() -> None:
    rules = re.findall(r"^\.docs-table thead th button\s*\{([^}]+)\}", _STYLES, re.M)
    assert len(rules) == 1
    declarations = dict(re.findall(r"([\w-]+):\s*([^;]+);", rules[0]))
    expected = {
        "background": "transparent", "border": "0", "padding": "10px var(--row-pad-x)",
        "font": "inherit", "color": "inherit", "width": "100%",
        "text-align": "inherit", "cursor": "pointer", "display": "block",
    }
    assert {name: declarations.get(name) for name in expected} == expected
    heading = re.search(r"^\.docs-table thead th\s*\{([^}]+)\}", _STYLES, re.M)
    assert heading is not None
    heading_declarations = dict(re.findall(r"([\w-]+):\s*([^;]+);", heading[1]))
    assert heading_declarations.get("padding") == "0"


def test_index_sort_buttons_have_an_accent_focus_outline() -> None:
    rules = re.findall(r"^\.docs-table thead th button:focus-visible\s*\{([^}]+)\}",
                       _STYLES, re.M)
    assert len(rules) == 1, "sort buttons need a visible keyboard focus rule"
    declarations = dict(re.findall(r"([\w-]+):\s*([^;]+);", rules[0]))
    assert declarations.get("outline") == "2px solid var(--accent)"


def test_pages_have_a_layout_for_a_phone() -> None:
    for page in (TestClient(app).get("/login").text, (_PUBLIC / "index.html").read_text("utf-8")):
        assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in page
    narrow = _STYLES.partition("@media (max-width")[2]
    assert all(part in narrow for part in (".docs-table", ".version-row", ".docchrome"))
