"""The IPC-2581 document written as text, element by element.

The bytes are those ElementTree writes for the same element tree, indented:
the declaration, then each element on its own line, two spaces in per
level, an element with no children closed on its own tag (``<Tag a="1" />``),
attribute values escaped as ElementTree escapes them, and a final newline.
An element's open tag is held back until its first child, so an element
that ends with none is written closed on its own tag.
"""

from __future__ import annotations

_DECLARATION = "<?xml version='1.0' encoding='utf-8'?>"
# The characters ElementTree escapes in an attribute value, as it escapes them.
_ESCAPES = str.maketrans(
    {
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "\r": "&#13;",
        "\n": "&#10;",
        "\t": "&#09;",
    }
)
_SPECIAL = frozenset('&<>"\r\n\t')
_INDENTS = ["\n" + "  " * depth for depth in range(64)]


def escaped(value: str) -> str:
    """An attribute value as ElementTree escapes it."""

    return value if _SPECIAL.isdisjoint(value) else value.translate(_ESCAPES)


def attrs(values: dict[str, str]) -> str:
    """Attributes in order, each value escaped: `` a="1" b="2"``."""

    return "".join(f' {key}="{escaped(value)}"' for key, value in values.items())


def _indent(depth: int) -> str:
    return _INDENTS[depth] if depth < len(_INDENTS) else "\n" + "  " * depth


class XmlText:
    """Elements written as text at a depth; ``open`` and ``close`` an
    element with children, ``empty`` one with none."""

    __slots__ = ("depth", "parts", "_pending")

    def __init__(self, depth: int = 0) -> None:
        self.depth = depth
        self.parts: list[str] = []
        # The open tag of the innermost element that has no child yet.
        self._pending: str | None = None

    def _flush(self) -> None:
        if self._pending is not None:
            self.parts.append(self._pending + ">")
            self._pending = None

    def open(self, tag: str, attributes: str = "") -> None:
        self._flush()
        self._pending = f"{_indent(self.depth)}<{tag}{attributes}"
        self.depth += 1

    def close(self, tag: str) -> None:
        self.depth -= 1
        if self._pending is not None:
            self.parts.append(self._pending + " />")
            self._pending = None
        else:
            self.parts.append(f"{_indent(self.depth)}</{tag}>")

    def empty(self, tag: str, attributes: str = "") -> None:
        self._flush()
        self.parts.append(f"{_indent(self.depth)}<{tag}{attributes} />")

    def scratch(self) -> XmlText:
        """A writer at this one's depth, whose text ``extend`` adds."""

        return XmlText(self.depth)

    def extend(self, other: XmlText) -> None:
        """Another writer's elements as this one's children."""

        if other.parts:
            self._flush()
            self.parts.extend(other.parts)


def document_text(root: str, namespace: str, body: XmlText) -> bytes:
    """The document: the declaration, the root element ``root`` (its
    attribute text, the namespace declared before it) holding ``body``'s
    elements, as UTF-8 with a final newline."""

    tag, _, attributes = root.partition(" ")
    head = f'{_DECLARATION}\n<{tag} xmlns="{escaped(namespace)}"'
    head += f" {attributes}" if attributes else ""
    if not body.parts:
        # codec: IPC-2581 XML is UTF-8
        return f"{head} />\n".encode()
    # codec: IPC-2581 XML is UTF-8
    return f"{head}>{''.join(body.parts)}\n</{tag}>\n".encode()


__all__ = ["XmlText", "attrs", "document_text", "escaped"]
