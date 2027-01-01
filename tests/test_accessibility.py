import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.render import render_markdown

_PUBLIC = Path(__file__).resolve().parent.parent / "public"
_SCRIPT = (_PUBLIC / "app.js").read_text(encoding="utf-8")
_STYLES = (_PUBLIC / "styles.css").read_text(encoding="utf-8")


@pytest.mark.parametrize("label, name", [("User ID", "user_id"), ("Password", "password")])
def test_login_labels_name_their_inputs(label: str, name: str) -> None:
    page = TestClient(app).get("/login").text
    form, = re.findall(r"<form\b[^>]*>(.*?)</form>", page, re.S)
    attributes, = re.findall(rf"<label\b([^>]*)>\s*{label}\s*</label>", form)
    target = re.search(r'\sfor="([^"]+)"', attributes)
    assert target is not None, f"{label} label needs a non-empty for attribute"
    field, = re.findall(rf'<input\b[^>]*\sname="{name}"[^>]*>', form)
    assert f' id="{target[1]}"' in field, f"{label} input needs the id its label names"


def _declarations(selector: str) -> dict[str, str]:
    rule, = re.findall(rf"^{re.escape(selector)}\s*\{{([^}}]+)\}}", _STYLES, re.M)
    return dict(re.findall(r"([\w-]+):\s*([^;]+);", rule))


def test_index_sort_buttons_inherit_the_heading_style() -> None:
    declarations = _declarations(".docs-table thead th button")
    assert declarations == declarations | {
        "background": "transparent", "border": "0", "padding": "10px var(--row-pad-x)",
        "font": "inherit", "color": "inherit", "width": "100%",
        "text-align": "inherit", "cursor": "pointer", "display": "block",
    }
    assert _declarations(".docs-table thead th")["padding"] == "0"


def test_the_focus_is_in_sight() -> None:
    sort_button = _declarations(".docs-table thead th button:focus-visible")
    assert sort_button["outline"] == "2px solid var(--accent)"
    # High contrast draws an outline in its own colour and drops a shadow.
    assert _declarations(".filterbar .field:focus-within")["outline"] == "2px solid transparent"
    assert "scroll-padding-top" in _declarations("html"), "the top bar covers what scrolls up"


def test_pages_have_a_layout_for_a_phone() -> None:
    login = TestClient(app).get("/login").text
    for page in (login, (_PUBLIC / "index.html").read_text("utf-8")):
        assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in page
    for styles in (login, _STYLES, render_markdown(b"", "")):  # "Desktop site" ignores that tag
        assert re.search(r"max-device-width: ?600px.*zoom: ?2\.4", styles)
    assert not re.search(r"\dvh(?! ?/ ?var\(--zoom)", _STYLES + login), "a vh the zoom enlarges"
    narrow = _STYLES.partition("@media (max-width")[2]
    assert all(part in narrow for part in (".docs-table", ".version-row", ".docchrome"))
