"""`get --text-only`: code blocks keep their layout, labels keep their own line."""
import pytest

from docs_hub_cli import cli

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
    assert cli.html_to_text(html.encode()) == text


@pytest.mark.parametrize("html", [
    "<dl><dt>Found by</dt><dd>A waterfall</dd></dl>",
    "<details><summary>Found by</summary>A waterfall</details>",
    "<select><option>Found by<option>A waterfall</select>",
    "<table><caption>Found by</caption>A waterfall</table>",
])
def test_a_label_stands_on_its_own_line(html):
    lines = cli.html_to_text(html.encode()).splitlines()
    assert [line for line in lines if line] == ["Found by", "A waterfall"]
