"""Lightweight phosphor-themed syntax highlighter (stdlib only)."""

from __future__ import annotations

import html
import re


_PY_KEYWORDS = frozenset(
    {
        "False",
        "None",
        "True",
        "and",
        "as",
        "assert",
        "async",
        "await",
        "break",
        "class",
        "continue",
        "def",
        "del",
        "elif",
        "else",
        "except",
        "finally",
        "for",
        "from",
        "global",
        "if",
        "import",
        "in",
        "is",
        "lambda",
        "match",
        "case",
        "nonlocal",
        "not",
        "or",
        "pass",
        "raise",
        "return",
        "try",
        "type",
        "while",
        "with",
        "yield",
    }
)

_PY_TOKEN_RE = re.compile(
    r"(?P<cmt>#[^\n]*)"
    r'|(?P<str>(?:[rRuUbBfF]{0,2})(?:"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'))'
    r"|(?P<dec>@[A-Za-z_][A-Za-z0-9_\.]*)"
    r"|(?P<num>\b(?:0[xXbBoO][0-9a-fA-F_]+|\d[\d_]*(?:\.[\d_]+)?(?:[eE][+-]?\d+)?)\b)"
    r"|(?P<id>\b[A-Za-z_][A-Za-z0-9_]*\b)"
    r"|(?P<op>[+\-*/%=<>!&|^~:;,\.\(\)\[\]\{\}]+)"
)
_PY_DIRECT_CLASSES = {
    "cmt": "tok-cmt",
    "str": "tok-str",
    "dec": "tok-dec",
    "num": "tok-num",
    "op": "tok-op",
}

_JSON_TOKEN_RE = re.compile(
    r'(?P<key>"(?:\\.|[^"\\])*"(?=\s*:))'
    r'|(?P<str>"(?:\\.|[^"\\])*")'
    r"|(?P<num>-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)"
    r"|(?P<kw>\b(?:true|false|null)\b)"
    r"|(?P<op>[\{\}\[\]:,])"
)

_SHELL_TOKEN_RE = re.compile(
    r"(?P<cmt>#[^\n]*)"
    r'|(?P<str>"(?:\\.|[^"\\\n])*"|\'[^\'\\\n]*\')'
    r"|(?P<dec>(?:(?<=\s)|^)--?[A-Za-z0-9][A-Za-z0-9_-]*)"
    r"|(?P<var>\$\{?[A-Za-z_][A-Za-z0-9_:]*\}?)"
    r"|(?P<kw>\b(?:uv|python|pip|pytest|git|cd|mkdir|run|add|install)\b)"
)

_TOML_TOKEN_RE = re.compile(
    r"(?P<cmt>#[^\n]*)"
    r"|(?P<cls>^\[\[?[^\]\n]+\]\]?)"
    r'|(?P<str>"(?:\\.|[^"\\\n])*"|\'[^\'\\\n]*\')'
    r"|(?P<kw>\b(?:true|false)\b)"
    r"|(?P<num>\b\d+(?:\.\d+)?\b)"
    r"|(?P<fn>^[A-Za-z0-9_.-]+(?=\s*=))",
    re.MULTILINE,
)

_TSP_TOKEN_RE = re.compile(
    r"(?P<cmt>//[^\n]*|/\*[\s\S]*?\*/)"
    r'|(?P<str>"(?:\\.|[^"\\\n])*")'
    r"|(?P<dec>@[A-Za-z_][A-Za-z0-9_\.]*)"
    r"|(?P<kw>\b(?:import|namespace|model|enum|union|scalar|alias|op|interface|extends|is|using)\b)"
    r"|(?P<cls>\b[A-Z][A-Za-z0-9_]*\b)"
    r"|(?P<num>\b\d+(?:\.\d+)?\b)"
)

_RUST_KEYWORDS = frozenset(
    {
        "as",
        "async",
        "await",
        "break",
        "const",
        "continue",
        "crate",
        "dyn",
        "else",
        "enum",
        "extern",
        "false",
        "fn",
        "for",
        "if",
        "impl",
        "in",
        "let",
        "loop",
        "match",
        "mod",
        "move",
        "mut",
        "pub",
        "ref",
        "return",
        "self",
        "Self",
        "static",
        "struct",
        "super",
        "trait",
        "true",
        "type",
        "unsafe",
        "use",
        "where",
        "while",
    }
)

_RUST_TOKEN_RE = re.compile(
    r"(?P<cmt>//[^\n]*|/\*[\s\S]*?\*/)"
    r'|(?P<str>b?r###"[\s\S]*?"###|b?r##"[\s\S]*?"##|b?r#"[\s\S]*?"#|b?r"[\s\S]*?"|b?"(?:\\.|[^"\\\n])*"|b?\'(?:\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F_]+\}|.)|[^\'\\\n])\')'
    r"|(?P<dec>#!?\[[^\]\n]+\])"
    r"|(?P<lt>'[A-Za-z_][A-Za-z0-9_]*\b)"
    r"|(?P<mac>\b[A-Za-z_][A-Za-z0-9_]*!)"
    r"|(?P<num>\b(?:0[xXbBoO][0-9a-fA-F_]+|\d[\d_]*(?:\.[\d_]+)?(?:[eE][+-]?\d+)?)(?:[iu](?:8|16|32|64|128|size)|f(?:32|64))?\b)"
    r"|(?P<id>\b[A-Za-z_][A-Za-z0-9_]*\b)"
    r"|(?P<op>[+\-*/%=<>!&|^~:;,\.\(\)\[\]\{\}?]+)"
)

_RUST_DIRECT_CLASSES = {
    "cmt": "tok-cmt",
    "str": "tok-str",
    "dec": "tok-dec",
    "lt": "tok-dec",
    "mac": "tok-fn",
    "num": "tok-num",
    "op": "tok-op",
}

_LANG_SPECS: dict[str, tuple[re.Pattern[str], dict[str, str]]] = {
    "json": (
        _JSON_TOKEN_RE,
        {
            "key": "tok-cls",
            "str": "tok-str",
            "num": "tok-num",
            "kw": "tok-kw",
            "op": "tok-op",
        },
    ),
    "jsonc": (
        _JSON_TOKEN_RE,
        {
            "key": "tok-cls",
            "str": "tok-str",
            "num": "tok-num",
            "kw": "tok-kw",
            "op": "tok-op",
        },
    ),
    "sh": (
        _SHELL_TOKEN_RE,
        {
            "cmt": "tok-cmt",
            "str": "tok-str",
            "dec": "tok-dec",
            "var": "tok-cls",
            "kw": "tok-kw",
        },
    ),
    "bash": (
        _SHELL_TOKEN_RE,
        {
            "cmt": "tok-cmt",
            "str": "tok-str",
            "dec": "tok-dec",
            "var": "tok-cls",
            "kw": "tok-kw",
        },
    ),
    "shell": (
        _SHELL_TOKEN_RE,
        {
            "cmt": "tok-cmt",
            "str": "tok-str",
            "dec": "tok-dec",
            "var": "tok-cls",
            "kw": "tok-kw",
        },
    ),
    "powershell": (
        _SHELL_TOKEN_RE,
        {
            "cmt": "tok-cmt",
            "str": "tok-str",
            "dec": "tok-dec",
            "var": "tok-cls",
            "kw": "tok-kw",
        },
    ),
    "ps1": (
        _SHELL_TOKEN_RE,
        {
            "cmt": "tok-cmt",
            "str": "tok-str",
            "dec": "tok-dec",
            "var": "tok-cls",
            "kw": "tok-kw",
        },
    ),
    "pwsh": (
        _SHELL_TOKEN_RE,
        {
            "cmt": "tok-cmt",
            "str": "tok-str",
            "dec": "tok-dec",
            "var": "tok-cls",
            "kw": "tok-kw",
        },
    ),
    "toml": (
        _TOML_TOKEN_RE,
        {
            "cmt": "tok-cmt",
            "cls": "tok-cls",
            "str": "tok-str",
            "kw": "tok-kw",
            "num": "tok-num",
            "fn": "tok-fn",
        },
    ),
    "tsp": (
        _TSP_TOKEN_RE,
        {
            "cmt": "tok-cmt",
            "str": "tok-str",
            "dec": "tok-dec",
            "kw": "tok-kw",
            "cls": "tok-cls",
            "num": "tok-num",
        },
    ),
    "typespec": (
        _TSP_TOKEN_RE,
        {
            "cmt": "tok-cmt",
            "str": "tok-str",
            "dec": "tok-dec",
            "kw": "tok-kw",
            "cls": "tok-cls",
            "num": "tok-num",
        },
    ),
}


def _span(cls: str, text: str) -> str:
    return f'<span class="{cls}">{html.escape(text)}</span>'


def _classify_python_ident(token: str, prev_kw: str) -> str:
    if token in _PY_KEYWORDS:
        return _span("tok-kw", token)
    if prev_kw == "def":
        return _span("tok-fn", token)
    if prev_kw == "class":
        return _span("tok-cls", token)
    if token[0].isupper() and not token.isupper():
        return _span("tok-cls", token)
    if token.isupper() and len(token) > 1:
        return _span("tok-dec", token)
    return html.escape(token)


def _highlight_python(code: str) -> str:
    out: list[str] = []
    pos = 0
    prev_kw = ""
    for match in _PY_TOKEN_RE.finditer(code):
        if match.start() > pos:
            out.append(html.escape(code[pos : match.start()]))
        pos = match.end()
        kind = match.lastgroup or ""
        token = match.group()
        if kind == "id":
            out.append(_classify_python_ident(token, prev_kw))
            prev_kw = token if token in {"def", "class"} else ""
        else:
            css_cls = _PY_DIRECT_CLASSES.get(kind)
            out.append(_span(css_cls, token) if css_cls else html.escape(token))
            if kind != "cmt" and token.strip():
                prev_kw = ""
    if pos < len(code):
        out.append(html.escape(code[pos:]))
    return "".join(out)


def _highlight_regex(
    code: str, pattern: re.Pattern[str], class_map: dict[str, str]
) -> str:
    out: list[str] = []
    pos = 0
    for match in pattern.finditer(code):
        if match.start() > pos:
            out.append(html.escape(code[pos : match.start()]))
        pos = match.end()
        css_cls = class_map.get(match.lastgroup or "")
        token = match.group()
        out.append(_span(css_cls, token) if css_cls else html.escape(token))
    if pos < len(code):
        out.append(html.escape(code[pos:]))
    return "".join(out)


def _classify_rust_ident(token: str, prev_kw: str) -> str:
    if token in _RUST_KEYWORDS:
        return _span("tok-kw", token)
    if prev_kw == "fn":
        return _span("tok-fn", token)
    if prev_kw in {"struct", "enum", "trait", "type"}:
        return _span("tok-cls", token)
    if token[0].isupper() and not token.isupper():
        return _span("tok-cls", token)
    if token.isupper() and len(token) > 1:
        return _span("tok-dec", token)
    return html.escape(token)


def _highlight_rust(code: str) -> str:
    out: list[str] = []
    pos = 0
    prev_kw = ""
    for match in _RUST_TOKEN_RE.finditer(code):
        if match.start() > pos:
            out.append(html.escape(code[pos : match.start()]))
        pos = match.end()
        kind = match.lastgroup or ""
        token = match.group()
        if kind == "id":
            out.append(_classify_rust_ident(token, prev_kw))
            prev_kw = token if token in {"fn", "struct", "enum", "trait", "type"} else ""
        else:
            css_cls = _RUST_DIRECT_CLASSES.get(kind)
            out.append(_span(css_cls, token) if css_cls else html.escape(token))
            if kind != "cmt" and token.strip():
                prev_kw = ""
    if pos < len(code):
        out.append(html.escape(code[pos:]))
    return "".join(out)


def highlight_code(code: str, language: str) -> str:
    lang = language.strip().lower()
    if lang in {"py", "python", "py3"}:
        return _highlight_python(code)
    if lang in {"rust", "rs"}:
        return _highlight_rust(code)
    spec = _LANG_SPECS.get(lang)
    if spec is not None:
        return _highlight_regex(code, spec[0], spec[1])
    return html.escape(code)


def render_code_block(
    code: str, language: str = "text", *, label: str | None = None
) -> str:
    lang = language.strip().lower() or "text"
    display = label or lang
    highlighted = highlight_code(code.rstrip("\n"), lang)
    return (
        '<div class="mk-code-block">'
        '<div class="mk-code-bar">'
        f"<span>{html.escape(display)}</span>"
        '<button type="button" class="mk-copy-btn">Copy</button>'
        "</div>"
        f'<pre><code class="lang-{html.escape(lang)}">{highlighted}</code></pre>'
        "</div>"
    )
