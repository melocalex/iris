"""Local, intraprocedural alias tracking on pinned Java, Kotlin and TypeScript trees."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from core.review.diff import Patch
from .jvm import decode_unicode_escapes

LANGUAGES = {".java": "java", ".kt": "kotlin", ".ts": "typescript", ".tsx": "tsx"}
_SCOPES = {"block", "statement_block", "class_body"}
_FUNCTIONS = {
    "method_declaration",
    "function_declaration",
    "function_expression",
    "arrow_function",
    "lambda_literal",
    "lambda_expression",
    "constructor_declaration",
    "method_definition",
}
_SENSITIVE = {"cvv", "pan", "cardnumber", "pinblock", "password", "secret"}
_MONEY = {"amount", "price", "balance", "totalamount", "fee", "grossamount", "netamount"}
_CALLS = {"method_invocation", "call_expression", "object_creation_expression"}
_DECL = {"variable_declarator", "property_declaration", "assignment_expression", "assignment"}
_BRANCHES = {
    "if_statement",
    "if_expression",
    "switch_statement",
    "when_expression",
    "for_statement",
    "while_statement",
    "try_statement",
    "try_expression",
    "ternary_expression",
}


@lru_cache
def language(name):
    from tree_sitter import Language

    if name == "java":
        import tree_sitter_java as grammar
    elif name == "kotlin":
        import tree_sitter_kotlin as grammar
    else:
        import tree_sitter_typescript as grammar

        return Language(grammar.language_tsx() if name == "tsx" else grammar.language_typescript())
    return Language(grammar.language())


def text(node):
    return node.text.decode("utf-8") if node else ""


def call(node):
    args = node.child_by_field_name("arguments")
    if args is None:
        args = next((c for c in node.named_children if c.type == "value_arguments"), None)
    target = node.child_by_field_name("function") or node.child_by_field_name("type")
    if node.type == "method_invocation":
        owner = text(node.child_by_field_name("object"))
        name = text(node.child_by_field_name("name"))
    else:
        target = target or node.named_children[0]
        owner, _, name = text(target).rpartition(".")
    return owner, name, args.named_children if args else []


def origin(node, env):
    if not node:
        return None
    if node.type in ("parenthesized_expression", "value_argument", "as_expression") and node.named_children:
        return origin(node.named_children[0], env)
    if node.type in ("identifier", "field_access", "navigation_expression", "member_expression"):
        key = text(node)
        if key in env:
            return env[key]
        leaf = key.rsplit(".", 1)[-1].lower()
        if leaf in _SENSITIVE:
            return "sensitive", ()
        if leaf in _MONEY:
            return "money", ()
    if node.type in _CALLS:
        owner, name, args = call(node)
        if name in ("toDouble", "doubleValue", "toFloat", "floatValue"):
            ref = env.get(owner, ("money", ()) if owner.rsplit(".", 1)[-1].lower() in _MONEY else None)
        elif name in ("Number", "parseFloat") and args:
            ref = origin(args[0], env)
        else:
            return None
        if ref and ref[0] == "money":
            return "float_money", ref[1]
    return None


class IncompleteTree(ValueError):
    """A parse gap with no source text in the diagnostic."""


def analyze_flow(path: str, source: str, patch: Patch):
    from tree_sitter import Parser

    name = LANGUAGES[Path(path).suffix.lower()]
    if name == "java":
        decoded = decode_unicode_escapes(source)
        if decoded.count("\n") != source.count("\n"):  # The line numbers would no longer be those of the file.
            raise IncompleteTree("semantic parse does not support an escaped line end")
        source = decoded
    # Java and Kotlin end a comment at a lone CR. Their grammars do not, so the comment would hide code.
    if name in ("java", "kotlin") and "\r" in source.replace("\r\n", "\n"):
        raise IncompleteTree("semantic parse does not support a lone CR")
    parser = Parser(language(name))
    tree = parser.parse(source.encode())
    if tree.root_node.has_error:
        node = tree.root_node
        while not (node.is_error or node.is_missing):
            child = next((c for c in node.children if c.has_error or c.is_missing), None)
            if child is None:
                break
            node = child
        raise IncompleteTree(f"semantic parse incomplete at line {node.start_point.row + 1}")
    results = []

    def changed(node):
        return tuple(n for n in range(node.start_point.row + 1, node.end_point.row + 2) if n in patch.added)

    def visit(node, env):
        if node.type in _FUNCTIONS:
            env = {}
        elif node.type in _SCOPES:
            env = env.copy()
        if node.type in _BRANCHES:
            for child in node.named_children:
                visit(child, env.copy())
            env.clear()  # No inference across unresolved control-flow joins.
            return
        if node.type in _DECL:
            children = node.named_children
            if len(children) < 2:
                return
            left = node.child_by_field_name("name") or node.child_by_field_name("left") or children[0]
            if left.type == "variable_declaration" and left.named_children:
                left = left.named_children[0]
            value = node.child_by_field_name("value") or node.child_by_field_name("right") or children[-1]
            visit(value, env)
            if left.type == "identifier":
                ref = origin(value, env)
                env[text(left)] = (ref[0], ref[1] + changed(node)) if ref else None
            return
        if node.type in _CALLS:
            owner, name, args = call(node)
            logging = owner.lower() in ("log", "logger", "timber", "console", "system.out") and name in (
                "log",
                "debug",
                "info",
                "warn",
                "error",
                "println",
                "d",
                "i",
                "w",
                "e",
            )
            charging = name in ("BigDecimal", "charge", "refund", "capture", "settle") or (owner, name) == (
                "BigDecimal",
                "valueOf",
            )
            for arg in args if logging or charging else ():
                ref = origin(arg, env)
                if not ref:
                    continue
                if logging and ref[0] == "sensitive":
                    category, message = "security", "Sensitive value reaches a log call. Confirm masking."
                elif charging and ref[0] == "float_money":
                    category, message = (
                        "integrity",
                        "Monetary value passes through floating point before a financial operation.",
                    )
                else:
                    continue
                edits = changed(node) or ref[1]
                if edits:
                    results.append(
                        dict(
                            path=path,
                            file_line=edits[0],
                            severity="fix",
                            category=category,
                            message=f"{message} Destination at line {node.start_point.row + 1}.",
                        )
                    )
                    break
        for child in node.named_children:
            visit(child, env)

    visit(tree.root_node, {})
    return results
