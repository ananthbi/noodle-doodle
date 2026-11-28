"""Split a PostgreSQL script into statements (asyncpg prepares one statement per execute).

Understands `--` line comments, `/* */` block comments, single-quoted strings (with '' escapes),
double-quoted identifiers and dollar-quoted bodies (`$$ ... $$`, `$tag$ ... $tag$`).
"""

from __future__ import annotations

import re

_DOLLAR_TAG = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$")


def split_sql(script: str) -> list[str]:
    statements: list[str] = []
    buf: list[str] = []
    i, n = 0, len(script)
    while i < n:
        ch = script[i]
        nxt = script[i + 1] if i + 1 < n else ""
        if ch == "-" and nxt == "-":
            end = script.find("\n", i)
            i = n if end == -1 else end + 1
            buf.append("\n")
            continue
        if ch == "/" and nxt == "*":
            end = script.find("*/", i + 2)
            i = n if end == -1 else end + 2
            buf.append(" ")
            continue
        if ch in ("'", '"'):
            j = i + 1
            while j < n:
                if script[j] == ch:
                    if j + 1 < n and script[j + 1] == ch:
                        j += 2
                        continue
                    break
                j += 1
            buf.append(script[i : j + 1])
            i = j + 1
            continue
        if ch == "$":
            m = _DOLLAR_TAG.match(script, i)
            if m:
                tag = m.group(0)
                end = script.find(tag, m.end())
                stop = n if end == -1 else end + len(tag)
                buf.append(script[i:stop])
                i = stop
                continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements
