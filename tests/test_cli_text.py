"""`get --text-only`: code blocks keep their layout, labels keep their own line."""
import subprocess
import sys
from pathlib import Path

import pytest

from docs_hub_cli._text import html_to_text

pytestmark = pytest.mark.portable


@pytest.mark.parametrize("html, text", [
    ("<p>Copy:</p><pre><code>on:\n  push:\n\tx  y\n</code></pre><p>a  b</p>",
     "Copy:\n\non:\n  push:\n\tx  y\n\na b\n"),
    ("<pre>\r\n  one\r\n\r\n\r\n\r\n  two</pre>", "  one\n\n\n\n  two\n"),
    ("<pre>def <b>f</b>():\n<span>    </span>pass</pre>", "def f():\n    pass\n"),
    ("<b>x</b><pre>\n</pre><b>y</b>", "**x**\n\n**y**\n"),
    ("<template><pre>x</template><p>a  b</p>", "a b\n"),
    ("<h2>a <pre>b\n  c</pre></h2>", "## a b c\n"),
], ids=["indentation", "blank-lines", "markup", "empty", "hidden", "heading"])
def test_a_code_block_comes_out_as_it_is(html, text):
    assert html_to_text(html.encode()) == text


@pytest.mark.parametrize("html, text", [
    ("<ol start=3><li>\n <p>A</p><p>B</p></li><li><b>C</b><ul><li>x</ul><li value=9>D</ol><li>E",
     "3. A\n\nB\n\n4. **C**\n\nx\n\n9. D\n\nE\n"),
    ("<ol><li></li><li>A<ol><li>B</ol><li><pre>  x\n y</pre></ol>",
     "1.\n\n2. A\n\n1. B\n\n3.\n  x\n y\n"),
    ("<nav><a>A</a><a>B</a></nav>(<a>C</a>, <a>D</a>)<pre><a>1</a><a>2</a></pre>",
     "A B\n(C, D)\n12\n"),
], ids=["numbers", "nested-empty-code", "links"])
def test_list_numbers_and_neighbouring_links_stay_readable(html, text):
    assert html_to_text(html.encode()) == text


@pytest.mark.parametrize("html", [
    "<dl><dt>Found by</dt><dd>A waterfall</dd></dl>",
    "<details><summary>Found by</summary>A waterfall</details>",
    "<select><option>Found by<option>A waterfall</select>",
    "<table><caption>Found by</caption>A waterfall</table>",
])
def test_a_label_stands_on_its_own_line(html):
    lines = html_to_text(html.encode()).splitlines()
    assert [line for line in lines if line] == ["Found by", "A waterfall"]


def test_starting_the_client_loads_no_module_that_only_one_command_needs():
    probe = "import sys, docs_hub_cli.cli; print(*sys.modules)"
    # -S: a site hook of the environment may load any module itself.
    loaded = subprocess.check_output([sys.executable, "-S", "-c", probe], text=True, timeout=60,
                                     cwd=Path(__file__).resolve().parents[1])
    assert {"html.parser", "mimetypes", "uuid"}.isdisjoint(loaded.split())
