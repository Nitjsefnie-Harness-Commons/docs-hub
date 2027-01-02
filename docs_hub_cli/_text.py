"""`get --text-only`: an HTML document as plain text."""
from __future__ import annotations

import re
from html.parser import HTMLParser

_SKIP_TAGS = {"script", "style", "head", "title", "noscript", "template"}
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_BLOCK_TAGS = {"p", "div", "br", "hr", "li", "tr", "section", "article",
               "header", "footer", "nav", "aside", "main", "ul", "ol",
               "table", "caption", "thead", "tbody", "blockquote", "pre", "figure",
               "figcaption", "dl", "dt", "dd", "details", "summary", "select",
               "optgroup", "option", "legend", "address"} | _HEADING_TAGS
# Stands for a piece of a code block while the text around it is tidied; decoded text has none.
_CODE_MARK = "\udc00"


def _number(attrs: list, name: str, default: int) -> int:
    try:
        return int(dict(attrs)[name])
    except (KeyError, TypeError, ValueError):
        return default


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []
        self._skip_depth = 0
        self._in_heading = False
        self._bold_depth = 0
        self._bold_open = False
        self._bold_end = -1
        self._pre_depth = 0
        self._pre_start = False
        self._lists: list[int | None] = []  # the next number of each open list, None in a <ul>
        self._item = ""
        self._link_end = -1
        self.code: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self._pre_start = False
        if self._skip_depth == 0 and tag == "pre":
            self._pre_depth += 1
            self._pre_start = True
        if self._skip_depth == 0 and tag in {"ol", "ul"}:
            self._lists.append(_number(attrs, "start", 1) if tag == "ol" else None)
        elif self._skip_depth == 0 and tag == "li" and self._lists:
            if (number := self._lists[-1]) is not None:
                number = _number(attrs, "value", number)
                # Kept for the first text: a <p> inside the item breaks the line once more.
                self._item += f"{number}. "
                self._lists[-1] = number + 1
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
        elif tag in _BLOCK_TAGS:
            self._parts.append(" " if self._in_heading else "\n")
            if self._skip_depth == 0 and tag in _HEADING_TAGS:
                self._in_heading = True
                self._parts.append("#" * int(tag[1]) + " ")
        elif self._skip_depth == 0 and tag in {"strong", "b"}:
            self._bold_depth += 1
        elif self._skip_depth == 0 and tag in {"td", "th"}:
            self._parts.append(" | ")
        elif tag == "a" and self._link_end == len(self._parts) and not self._pre_depth:
            # Only the style sheet sets these links apart.
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if self._skip_depth == 0 and tag == "pre" and self._pre_depth:
            self._pre_depth -= 1
            if self._parts[-1] == _CODE_MARK:
                # The end of the block breaks the line already.
                self.code[-1] = self.code[-1].removesuffix("\n")
        if self._skip_depth == 0:
            if tag == "li" and self._item:
                self._parts.append(self._item)
                self._item = ""
            elif tag in {"ol", "ul"} and self._lists:
                self._lists.pop()
            elif tag == "a":
                self._link_end = len(self._parts)
        if tag in _SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
        elif tag in _BLOCK_TAGS:
            if self._skip_depth == 0 and tag in _HEADING_TAGS:
                self._in_heading = False
            self._parts.append(" " if self._in_heading else "\n")
        elif self._skip_depth == 0 and tag in {"strong", "b"} and self._bold_depth:
            self._bold_depth -= 1
            if self._bold_depth == 0 and self._bold_open:
                self._parts.append("**")
                self._bold_end = len(self._parts) - 1
                self._bold_open = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            if self._item and data.strip():
                self._parts.append(self._item + "\n" * bool(self._pre_depth))
                self._item = ""
                data = data if self._pre_depth else data.lstrip()
            if self._pre_depth and not self._in_heading:
                if self._pre_start:
                    # HTML drops a line break right after <pre>.
                    self._pre_start = False
                    data = data.removeprefix("\n")
                if data:
                    self.code.append(data)
                    self._parts.append(_CODE_MARK)
                return
            if self._in_heading:
                data = re.sub(r"\s+", " ", data)
            if self._bold_depth and not self._bold_open and data.strip():
                # Merge touching runs without mistaking literal ** for a closing marker.
                if self._parts and self._bold_end == len(self._parts) - 1:
                    self._parts.pop()
                else:
                    self._parts.append("**")
                self._bold_end = -1
                self._bold_open = True
            self._parts.append(data)

    def text(self) -> str:
        return "".join(self._parts)


def html_to_text(raw: bytes) -> str:
    parser = _TextExtractor()
    parser.feed(re.sub(r"\r\n?", "\n", raw.decode("utf-8", "replace")))
    parser.close()
    lines = [re.sub(r"[ \t\f\v]+", " ", ln).strip()
             for ln in parser.text().splitlines()]
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    code = iter(parser.code)
    out = re.sub(_CODE_MARK, lambda _: next(code), out)
    return out + "\n" if out else ""
