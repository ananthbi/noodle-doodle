"""HTML -> plain text with the stdlib parser. No JS, no CSS, no external resources.

Hidden text (e.g. `display:none`) is deliberately kept: it is where injection attempts hide, and the
agents lane scans and fences everything the fetcher returns.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

_SKIP = frozenset(
    {"script", "style", "noscript", "template", "svg", "iframe", "object", "embed", "head"}
)
_BLOCK = frozenset(
    {
        "p", "div", "br", "li", "ul", "ol", "tr", "table", "section", "article", "header",
        "footer", "nav", "main", "aside", "h1", "h2", "h3", "h4", "h5", "h6", "title", "blockquote",
        "pre", "hr", "form", "dd", "dt",
    }
)  # fmt: skip
_VOID = frozenset(
    {"br", "hr", "img", "input", "meta", "link", "area", "base", "col", "wbr", "source"}
)


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
        elif tag in _SKIP and tag not in _VOID:
            self._skip_depth += 1
        if tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag in _SKIP and self._skip_depth:
            self._skip_depth -= 1
        if tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title or not self._skip_depth:
            self.parts.append(data)


def html_to_text(markup: str, max_chars: int) -> tuple[str, bool]:
    """Return (text, truncated). Whitespace is collapsed per line; blank lines are dropped."""
    parser = _Extractor()
    parser.feed(markup)
    parser.close()
    lines = (
        re.sub(r"[ \t\r\f\v\xa0]+", " ", line).strip() for line in "".join(parser.parts).split("\n")
    )
    text = "\n".join(line for line in lines if line)
    if len(text) > max_chars:
        return text[:max_chars], True
    return text, False


def plain_to_text(body: str, max_chars: int) -> tuple[str, bool]:
    text = "\n".join(line.strip() for line in body.splitlines() if line.strip())
    if len(text) > max_chars:
        return text[:max_chars], True
    return text, False
