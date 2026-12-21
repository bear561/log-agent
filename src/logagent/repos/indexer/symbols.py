# -*- coding: utf-8 -*-
"""
@File    : src/logagent/repos/indexer/symbols.py
@Time    : 2026-12-15
@Author  : Xiong Jie
@Desc    : tree-sitter 多语言符号提取：类/接口/方法/函数定义、签名与注释摘要
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel
from tree_sitter_language_pack import get_parser

from logagent.repos.indexer.languages import grammar_for

MAX_SYMBOLS_PER_FILE = 200
_COMMENT_TYPES = {"line_comment", "block_comment", "comment"}
_SIGNATURE_MAX_CHARS = 300
_DOC_MAX_CHARS = 500
_PYTHON_SUFFIXES = (".py",)
_JS_TS_SUFFIXES = (".d.ts", ".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs")
_RUST_SUFFIXES = (".rs",)
_CSHARP_SUFFIXES = (".cs",)
_PHP_SUFFIXES = (".php",)
_RUBY_SUFFIXES = (".rb",)
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")

SymbolKind = Literal[
    "class", "interface", "method", "function", "struct", "constructor"
]


class SymbolInfo(BaseModel):
    symbol: str
    kind: SymbolKind
    language: str
    start_line: int
    end_line: int
    signature: str
    doc: str | None = None


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _node_text(source_bytes: bytes, node: Any) -> str:
    return _decode(source_bytes[node.start_byte : node.end_byte])


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _line_span(node: Any) -> tuple[int, int]:
    return node.start_point[0] + 1, node.end_point[0] + 1


def _field_text(source_bytes: bytes, node: Any, field: str) -> str | None:
    child = node.child_by_field_name(field)
    if child is None:
        return None
    text = _node_text(source_bytes, child).strip()
    return text or None


def _signature(
    source_bytes: bytes,
    node: Any,
    *,
    body: Any | None = None,
    start_node: Any | None = None,
) -> str:
    anchor = start_node or node
    body_node = body if body is not None else node.child_by_field_name("body")
    if body_node is not None and body_node.start_byte > anchor.start_byte:
        raw = _decode(source_bytes[anchor.start_byte : body_node.start_byte])
    else:
        raw = "\n".join(_node_text(source_bytes, anchor).splitlines()[:3])
    return _collapse(raw)[:_SIGNATURE_MAX_CHARS]


def _clean_comment(raw: str) -> str | None:
    text = raw.strip()
    if text.startswith("///") or text.startswith("//!"):
        text = text[3:]
    elif text.startswith("//"):
        text = text[2:]
    elif text.startswith("#"):
        text = text[1:]
    elif text.startswith("/*"):
        text = text[2:]
        if text.rstrip().endswith("*/"):
            text = text.rstrip()[:-2]
        lines = [re.sub(r"^\s*\*\s?", "", line) for line in text.splitlines()]
        text = "\n".join(lines)
    cleaned = text.strip()
    return cleaned or None


def _preceding_doc(
    source_bytes: bytes, anchor: Any, *, max_chunks: int = 10
) -> str | None:
    chunks: list[str] = []
    sibling = anchor.prev_named_sibling
    while (
        sibling is not None
        and sibling.type in ("attribute_list", "attribute_item")
    ):
        sibling = sibling.prev_named_sibling
    while (
        sibling is not None
        and sibling.type in _COMMENT_TYPES
        and len(chunks) < max_chunks
    ):
        chunks.append(_node_text(source_bytes, sibling))
        sibling = sibling.prev_named_sibling
    if not chunks:
        return None
    cleaned = [
        cleaned_item
        for cleaned_item in (_clean_comment(item) for item in reversed(chunks))
        if cleaned_item
    ]
    if not cleaned:
        return None
    return "\n".join(cleaned).strip()[:_DOC_MAX_CHARS] or None


def _module_name(path: str, suffixes: tuple[str, ...]) -> str:
    normalized = path.replace("\\", "/")
    lowered = normalized.lower()
    for suffix in suffixes:
        if lowered.endswith(suffix):
            normalized = normalized[: -len(suffix)]
            break
    dotted = normalized.replace("/", ".").strip(".")
    return dotted


def _python_string_content(raw: str) -> str | None:
    text = raw.strip()
    text = re.sub(r"^[rRuUbBfF]{0,2}(?=[\"'])", "", text)
    for quote in ('"""', "'''"):
        if text.startswith(quote) and text.endswith(quote) and len(text) >= 6:
            text = text[3:-3]
            break
    else:
        for quote in ('"', "'"):
            if text.startswith(quote) and text.endswith(quote) and len(text) >= 2:
                text = text[1:-1]
                break
    cleaned = text.strip()
    return cleaned[:_DOC_MAX_CHARS] or None


def _python_doc(source_bytes: bytes, defn: Any) -> str | None:
    body = defn.child_by_field_name("body")
    if body is None:
        return None
    for child in body.children:
        if child.type in _COMMENT_TYPES or child.type in (
            "newline",
            "indent",
            "dedent",
        ):
            continue
        if child.type == "string":
            return _python_string_content(_node_text(source_bytes, child))
        if child.type in ("expression_statement", "concatenated_string"):
            for sub in child.children:
                if sub.type == "string":
                    return _python_string_content(
                        _node_text(source_bytes, sub)
                    )
            return None
        return None
    return None


def _append_symbol(
    symbols: list[SymbolInfo],
    *,
    source_bytes: bytes,
    node: Any,
    anchor: Any,
    symbol: str,
    kind: SymbolKind,
    language: str,
    doc: str | None,
    body: Any | None = None,
    signature_start: Any | None = None,
) -> None:
    start_line, end_line = _line_span(anchor)
    if start_line < 1 or end_line < start_line:
        return
    symbols.append(
        SymbolInfo(
            symbol=symbol,
            kind=kind,
            language=language,
            start_line=start_line,
            end_line=end_line,
            signature=_signature(
                source_bytes,
                node,
                body=body,
                start_node=signature_start or anchor,
            ),
            doc=doc[:_DOC_MAX_CHARS] if doc else None,
        )
    )


def _java_package(source_bytes: bytes, root: Any) -> str | None:
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "package_declaration":
            text = _node_text(source_bytes, node)
            match = re.match(r"^\s*package\s+([\w.]+)\s*;", text)
            return match.group(1) if match else None
        stack.extend(reversed(node.children))
    return None


def _extract_java(source_bytes: bytes, tree: Any) -> list[SymbolInfo]:
    package = _java_package(source_bytes, tree.root_node)
    symbols: list[SymbolInfo] = []

    def add(
        node: Any,
        kind: SymbolKind,
        name: str,
        scope: list[str],
    ) -> None:
        parts = [part for part in [package, *scope, name] if part]
        _append_symbol(
            symbols,
            source_bytes=source_bytes,
            node=node,
            anchor=node,
            symbol=".".join(parts),
            kind=kind,
            language="java",
            doc=_preceding_doc(source_bytes, node),
        )

    def walk(node: Any, scope: list[str]) -> None:
        for child in node.children:
            node_type = child.type
            if node_type in (
                "class_declaration",
                "interface_declaration",
                "enum_declaration",
                "record_declaration",
            ):
                name = _field_text(source_bytes, child, "name")
                if not name:
                    walk(child, scope)
                    continue
                kind: SymbolKind = (
                    "interface"
                    if node_type == "interface_declaration"
                    else "class"
                )
                add(child, kind, name, scope)
                body = child.child_by_field_name("body")
                if body is not None:
                    walk(body, scope + [name])
                continue
            if node_type in ("method_declaration", "constructor_declaration"):
                name = _field_text(source_bytes, child, "name")
                if name:
                    add(
                        child,
                        "method"
                        if node_type == "method_declaration"
                        else "constructor",
                        name,
                        scope,
                    )
                continue
            walk(child, scope)

    walk(tree.root_node, [])
    return symbols


def _extract_python(
    source_bytes: bytes, tree: Any, path: str
) -> list[SymbolInfo]:
    module = _module_name(path, _PYTHON_SUFFIXES)
    symbols: list[SymbolInfo] = []

    def handle_def(
        defn: Any, anchor: Any, scope: list[str], enclosing_kind: str | None
    ) -> None:
        name = _field_text(source_bytes, defn, "name")
        if not name:
            return
        if defn.type == "class_definition":
            kind: SymbolKind = "class"
        else:
            kind = "method" if enclosing_kind == "class_definition" else "function"
        parts = [part for part in [module, *scope, name] if part]
        _append_symbol(
            symbols,
            source_bytes=source_bytes,
            node=defn,
            anchor=anchor,
            symbol=".".join(parts),
            kind=kind,
            language="python",
            doc=_python_doc(source_bytes, defn),
        )
        body = defn.child_by_field_name("body")
        if body is not None:
            walk(body, scope + [name], defn.type)

    def walk(node: Any, scope: list[str], enclosing_kind: str | None) -> None:
        for child in node.children:
            node_type = child.type
            if node_type == "decorated_definition":
                defn = next(
                    (
                        item
                        for item in child.children
                        if item.type
                        in ("function_definition", "class_definition")
                    ),
                    None,
                )
                if defn is not None:
                    handle_def(defn, child, scope, enclosing_kind)
                else:
                    walk(child, scope, enclosing_kind)
                continue
            if node_type in ("function_definition", "class_definition"):
                handle_def(child, child, scope, enclosing_kind)
                continue
            walk(child, scope, enclosing_kind)

    walk(tree.root_node, [], None)
    return symbols


def _go_package(source_bytes: bytes, root: Any) -> str | None:
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "package_clause":
            for child in node.children:
                if child.type == "package_identifier":
                    return _node_text(source_bytes, child).strip()
            parts = _node_text(source_bytes, node).strip().split()
            return parts[-1] if parts else None
        stack.extend(reversed(node.children))
    return None


def _go_receiver_type(source_bytes: bytes, method_node: Any) -> str | None:
    receiver = method_node.child_by_field_name("receiver")
    if receiver is None:
        return None

    def find(node: Any) -> str | None:
        if node.type == "type_identifier":
            return _node_text(source_bytes, node).strip().lstrip("*") or None
        for child in node.children:
            found = find(child)
            if found:
                return found
        return None

    return find(receiver)


def _extract_go(source_bytes: bytes, tree: Any) -> list[SymbolInfo]:
    package = _go_package(source_bytes, tree.root_node)
    symbols: list[SymbolInfo] = []

    def add(
        node: Any,
        kind: SymbolKind,
        name: str,
        scope: list[str],
        *,
        anchor: Any | None = None,
        signature_start: Any | None = None,
    ) -> None:
        parts = [part for part in [package, *scope, name] if part]
        anchor_node = anchor or node
        _append_symbol(
            symbols,
            source_bytes=source_bytes,
            node=node,
            anchor=anchor_node,
            symbol=".".join(parts),
            kind=kind,
            language="go",
            doc=_preceding_doc(source_bytes, anchor_node),
            signature_start=signature_start or node,
        )

    def walk(node: Any) -> None:
        for child in node.children:
            node_type = child.type
            if node_type == "function_declaration":
                name = _field_text(source_bytes, child, "name")
                if name:
                    add(child, "function", name, [])
                continue
            if node_type == "method_declaration":
                name = _field_text(source_bytes, child, "name")
                if name:
                    receiver_type = _go_receiver_type(source_bytes, child)
                    scope = [receiver_type] if receiver_type else []
                    add(child, "method", name, scope)
                continue
            if node_type == "type_spec":
                type_node = child.child_by_field_name("type")
                if type_node is not None and type_node.type == "struct_type":
                    name = _field_text(source_bytes, child, "name")
                    if name:
                        parent = child.parent
                        anchor = (
                            parent
                            if parent is not None
                            and parent.type == "type_declaration"
                            else child
                        )
                        add(
                            child,
                            "struct",
                            name,
                            [],
                            anchor=anchor,
                            signature_start=child,
                        )
                continue
            walk(child)

    walk(tree.root_node)
    return symbols


def _js_comment_anchor(node: Any) -> Any:
    anchor = node
    wrapper_types = (
        "export_statement",
        "lexical_declaration",
        "variable_declaration",
    )
    while (
        anchor.parent is not None
        and anchor.parent.type in wrapper_types
    ):
        anchor = anchor.parent
    return anchor


def _extract_js_ts(
    source_bytes: bytes,
    tree: Any,
    path: str,
    language: str,
) -> list[SymbolInfo]:
    module = _module_name(path, _JS_TS_SUFFIXES)
    symbols: list[SymbolInfo] = []

    def add(
        node: Any,
        kind: SymbolKind,
        name: str,
        scope: list[str],
        *,
        body: Any | None = None,
    ) -> None:
        parts = [part for part in [module, *scope, name] if part]
        _append_symbol(
            symbols,
            source_bytes=source_bytes,
            node=node,
            anchor=node,
            symbol=".".join(parts),
            kind=kind,
            language=language,
            doc=_preceding_doc(source_bytes, _js_comment_anchor(node)),
            body=body,
        )

    def walk(
        node: Any, scope: list[str], enclosing_kind: str | None
    ) -> None:
        for child in node.children:
            node_type = child.type
            if node_type in ("class_declaration", "abstract_class_declaration"):
                name = _field_text(source_bytes, child, "name")
                if name:
                    add(child, "class", name, scope)
                    body = child.child_by_field_name("body")
                    if body is not None:
                        walk(body, scope + [name], node_type)
                continue
            if node_type == "interface_declaration":
                name = _field_text(source_bytes, child, "name")
                if name:
                    add(child, "interface", name, scope)
                continue
            if node_type == "method_definition":
                name = _field_text(source_bytes, child, "name")
                if name:
                    kind: SymbolKind = (
                        "method"
                        if enclosing_kind
                        in ("class_declaration", "abstract_class_declaration")
                        else "function"
                    )
                    add(child, kind, name, scope)
                    body = child.child_by_field_name("body")
                    if body is not None:
                        walk(body, scope + [name], node_type)
                continue
            if node_type in (
                "function_declaration",
                "generator_function_declaration",
            ):
                name = _field_text(source_bytes, child, "name")
                if name:
                    add(child, "function", name, scope)
                    body = child.child_by_field_name("body")
                    if body is not None:
                        walk(body, scope + [name], node_type)
                continue
            if node_type == "variable_declarator":
                value = child.child_by_field_name("value")
                name = _field_text(source_bytes, child, "name")
                if (
                    value is not None
                    and value.type in ("arrow_function", "function_expression")
                    and name
                    and _IDENTIFIER_RE.match(name)
                ):
                    body = value.child_by_field_name("body")
                    add(child, "function", name, scope, body=body)
                    if body is not None:
                        walk(body, scope + [name], node_type)
                    continue
            walk(child, scope, enclosing_kind)

    walk(tree.root_node, [], None)
    return symbols


def _rust_type_name(source_bytes: bytes, type_node: Any | None) -> str | None:
    if type_node is None:
        return None
    stack = [type_node]
    while stack:
        node = stack.pop(0)
        if node.type == "type_identifier":
            text = _node_text(source_bytes, node).strip().lstrip("&*")
            if text:
                return text
        stack.extend(node.children)
    return None


def _extract_rust(
    source_bytes: bytes, tree: Any, path: str
) -> list[SymbolInfo]:
    module = _module_name(path, _RUST_SUFFIXES)
    symbols: list[SymbolInfo] = []

    def add(
        node: Any,
        kind: SymbolKind,
        name: str,
        scope: list[str],
        *,
        body: Any | None = None,
    ) -> None:
        parts = [part for part in [module, *scope, name] if part]
        _append_symbol(
            symbols,
            source_bytes=source_bytes,
            node=node,
            anchor=node,
            symbol=".".join(parts),
            kind=kind,
            language="rust",
            doc=_preceding_doc(source_bytes, node),
            body=body,
        )

    def walk(
        node: Any, scope: list[str], enclosing: str | None
    ) -> None:
        for child in node.children:
            node_type = child.type
            if node_type == "struct_item":
                name = _field_text(source_bytes, child, "name")
                if name:
                    add(child, "struct", name, scope)
                continue
            if node_type == "enum_item":
                name = _field_text(source_bytes, child, "name")
                if name:
                    add(child, "class", name, scope)
                continue
            if node_type == "trait_item":
                name = _field_text(source_bytes, child, "name")
                if name:
                    add(child, "interface", name, scope)
                    body = child.child_by_field_name("body")
                    if body is not None:
                        walk(body, scope + [name], "trait")
                continue
            if node_type == "impl_item":
                type_name = _rust_type_name(
                    source_bytes, child.child_by_field_name("type")
                )
                new_scope = scope + ([type_name] if type_name else [])
                body = child.child_by_field_name("body")
                if body is not None:
                    walk(body, new_scope, "impl")
                else:
                    walk(child, new_scope, "impl")
                continue
            if node_type in ("function_item", "function_signature_item"):
                name = _field_text(source_bytes, child, "name")
                if name:
                    kind: SymbolKind = (
                        "method" if enclosing in ("impl", "trait") else "function"
                    )
                    add(
                        child,
                        kind,
                        name,
                        scope,
                        body=child.child_by_field_name("body"),
                    )
                continue
            walk(child, scope, enclosing)

    walk(tree.root_node, [], None)
    return symbols


def _extract_csharp(
    source_bytes: bytes, tree: Any, path: str
) -> list[SymbolInfo]:
    module = _module_name(path, _CSHARP_SUFFIXES)
    symbols: list[SymbolInfo] = []

    def add(
        node: Any,
        kind: SymbolKind,
        name: str,
        scope: list[str],
        namespace: list[str],
        *,
        body: Any | None = None,
    ) -> None:
        prefix = namespace or [module]
        parts = [part for part in [*prefix, *scope, name] if part]
        _append_symbol(
            symbols,
            source_bytes=source_bytes,
            node=node,
            anchor=node,
            symbol=".".join(parts),
            kind=kind,
            language="csharp",
            doc=_preceding_doc(source_bytes, node),
            body=body,
        )

    def walk(node: Any, namespace: list[str], scope: list[str]) -> None:
        current_ns = namespace
        for child in node.children:
            node_type = child.type
            if node_type in (
                "namespace_declaration",
                "file_scoped_namespace_declaration",
            ):
                name_node = child.child_by_field_name("name")
                ns_text = (
                    _node_text(source_bytes, name_node).strip()
                    if name_node is not None
                    else ""
                )
                parts = [
                    item.strip()
                    for item in ns_text.split(".")
                    if item.strip()
                ]
                current_ns = namespace + parts
                if node_type == "namespace_declaration":
                    walk(child, current_ns, scope)
                continue
            if node_type in (
                "class_declaration",
                "interface_declaration",
                "struct_declaration",
                "enum_declaration",
                "record_declaration",
            ):
                name = _field_text(source_bytes, child, "name")
                if not name:
                    walk(child, current_ns, scope)
                    continue
                if node_type == "interface_declaration":
                    kind: SymbolKind = "interface"
                elif node_type == "struct_declaration":
                    kind = "struct"
                else:
                    kind = "class"
                add(
                    child,
                    kind,
                    name,
                    scope,
                    current_ns,
                    body=child.child_by_field_name("body"),
                )
                body = child.child_by_field_name("body")
                if body is not None:
                    walk(body, current_ns, scope + [name])
                continue
            if node_type == "method_declaration":
                name = _field_text(source_bytes, child, "name")
                if name:
                    add(
                        child,
                        "method",
                        name,
                        scope,
                        current_ns,
                        body=child.child_by_field_name("body"),
                    )
                continue
            if node_type == "constructor_declaration":
                name = _field_text(source_bytes, child, "name")
                if name:
                    add(
                        child,
                        "constructor",
                        name,
                        scope,
                        current_ns,
                        body=child.child_by_field_name("body"),
                    )
                continue
            walk(child, current_ns, scope)

    walk(tree.root_node, [], [])
    return symbols


def _extract_php(
    source_bytes: bytes, tree: Any, path: str
) -> list[SymbolInfo]:
    module = _module_name(path, _PHP_SUFFIXES)
    symbols: list[SymbolInfo] = []

    def add(
        node: Any,
        kind: SymbolKind,
        name: str,
        scope: list[str],
        namespace: list[str],
        *,
        body: Any | None = None,
    ) -> None:
        prefix = namespace or [module]
        parts = [part for part in [*prefix, *scope, name] if part]
        _append_symbol(
            symbols,
            source_bytes=source_bytes,
            node=node,
            anchor=node,
            symbol=".".join(parts),
            kind=kind,
            language="php",
            doc=_preceding_doc(source_bytes, node),
            body=body,
        )

    def namespace_parts(value: str) -> list[str]:
        cleaned = value.replace(" ", "").strip("\\")
        return [item for item in cleaned.split("\\") if item]

    def walk(
        node: Any, namespace: list[str], scope: list[str]
    ) -> None:
        current_ns = namespace
        for child in node.children:
            node_type = child.type
            if node_type == "namespace_definition":
                name_node = child.child_by_field_name("name")
                ns_text = (
                    _node_text(source_bytes, name_node).strip()
                    if name_node is not None
                    else ""
                )
                parts = namespace_parts(ns_text)
                body = child.child_by_field_name("body")
                if body is not None:
                    walk(child, parts, scope)
                else:
                    current_ns = parts
                continue
            if node_type in (
                "class_declaration",
                "interface_declaration",
                "trait_declaration",
                "enum_declaration",
            ):
                name = _field_text(source_bytes, child, "name")
                if not name:
                    walk(child, current_ns, scope)
                    continue
                if node_type == "interface_declaration":
                    kind: SymbolKind = "interface"
                elif node_type == "trait_declaration":
                    kind = "interface"
                else:
                    kind = "class"
                body = child.child_by_field_name("body")
                add(
                    child,
                    kind,
                    name,
                    scope,
                    current_ns,
                    body=body,
                )
                if body is not None:
                    walk(body, current_ns, scope + [name])
                continue
            if node_type == "method_declaration":
                name = _field_text(source_bytes, child, "name")
                if name:
                    add(
                        child,
                        "method",
                        name,
                        scope,
                        current_ns,
                        body=child.child_by_field_name("body"),
                    )
                continue
            if node_type == "function_definition":
                name = _field_text(source_bytes, child, "name")
                if name:
                    add(
                        child,
                        "function",
                        name,
                        scope,
                        current_ns,
                        body=child.child_by_field_name("body"),
                    )
                continue
            walk(child, current_ns, scope)

    walk(tree.root_node, [], [])
    return symbols


def _ruby_body(node: Any) -> Any | None:
    body = node.child_by_field_name("body")
    if body is not None:
        return body
    for child in node.children:
        if child.type == "body_statement":
            return child
    return None


def _ruby_doc_anchor(node: Any) -> Any:
    anchor = node
    while (
        anchor.parent is not None
        and anchor.parent.type == "body_statement"
        and anchor.prev_named_sibling is None
    ):
        anchor = anchor.parent
    return anchor


def _extract_ruby(
    source_bytes: bytes, tree: Any, path: str
) -> list[SymbolInfo]:
    module = _module_name(path, _RUBY_SUFFIXES)
    symbols: list[SymbolInfo] = []

    def add(
        node: Any,
        kind: SymbolKind,
        name: str,
        scope: list[str],
        *,
        body: Any | None = None,
    ) -> None:
        parts = [part for part in [module, *scope, name] if part]
        _append_symbol(
            symbols,
            source_bytes=source_bytes,
            node=node,
            anchor=node,
            symbol=".".join(parts),
            kind=kind,
            language="ruby",
            doc=_preceding_doc(
                source_bytes, _ruby_doc_anchor(node)
            ),
            body=body,
        )

    def walk(node: Any, scope: list[str]) -> None:
        for child in node.children:
            node_type = child.type
            if node_type in ("module", "class"):
                name = _field_text(source_bytes, child, "name")
                if not name:
                    walk(child, scope)
                    continue
                kind: SymbolKind = (
                    "interface" if node_type == "module" else "class"
                )
                body = _ruby_body(child)
                add(child, kind, name, scope, body=body)
                if body is not None:
                    walk(body, scope + [name])
                continue
            if node_type in ("method", "singleton_method"):
                name = _field_text(source_bytes, child, "name")
                if name:
                    kind = "method" if scope else "function"
                    add(
                        child,
                        kind,
                        name,
                        scope,
                        body=_ruby_body(child),
                    )
                continue
            walk(child, scope)

    walk(tree.root_node, [])
    return symbols


def extract_symbols(
    path: str, source: str, language: str
) -> list[SymbolInfo]:
    """提取源码中的符号定义；未支持语言或解析失败返回空列表（不抛异常）。"""
    grammar: Any | None = grammar_for(language, path)
    if grammar is None:
        return []
    try:
        parser = get_parser(grammar)
        source_bytes = source.encode("utf-8")
        tree = parser.parse(source_bytes)
        if language == "java":
            symbols = _extract_java(source_bytes, tree)
        elif language == "python":
            symbols = _extract_python(source_bytes, tree, path)
        elif language == "go":
            symbols = _extract_go(source_bytes, tree)
        elif language in ("typescript", "javascript"):
            symbols = _extract_js_ts(
                source_bytes, tree, path, language
            )
        elif language == "rust":
            symbols = _extract_rust(source_bytes, tree, path)
        elif language == "csharp":
            symbols = _extract_csharp(source_bytes, tree, path)
        elif language == "php":
            symbols = _extract_php(source_bytes, tree, path)
        elif language == "ruby":
            symbols = _extract_ruby(source_bytes, tree, path)
        else:
            return []
        symbols.sort(key=lambda item: (item.start_line, item.symbol))
        return symbols[:MAX_SYMBOLS_PER_FILE]
    except Exception:
        return []


__all__ = ["MAX_SYMBOLS_PER_FILE", "SymbolInfo", "extract_symbols"]
