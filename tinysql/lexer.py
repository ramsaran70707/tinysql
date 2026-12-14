"""SQL tokenizer."""
from __future__ import annotations

import re
from dataclasses import dataclass


class SQLError(Exception):
    pass


KEYWORDS = {
    "SELECT", "FROM", "WHERE", "INSERT", "INTO", "VALUES", "UPDATE", "SET", "DELETE",
    "CREATE", "TABLE", "DROP", "INDEX", "ON", "AND", "OR", "NOT", "NULL", "IS", "IN",
    "LIKE", "BETWEEN", "ORDER", "BY", "ASC", "DESC", "LIMIT", "OFFSET", "GROUP", "HAVING",
    "AS", "DISTINCT", "JOIN", "INNER", "LEFT", "OUTER", "PRIMARY", "KEY", "UNIQUE",
    "TRUE", "FALSE", "IF", "EXISTS", "BEGIN", "COMMIT", "ROLLBACK", "TRANSACTION",
    "INT", "INTEGER", "REAL", "FLOAT", "TEXT", "VARCHAR", "BOOL", "BOOLEAN", "CASE",
    "WHEN", "THEN", "ELSE", "END", "DEFAULT",
}

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<num>\d+\.\d*|\.\d+|\d+)
  | (?P<str>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*")
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|<>|!=|\|\||[=<>+\-*/%(),.;])
""", re.VERBOSE)


@dataclass(frozen=True)
class Token:
    kind: str   # NUM, STR, IDENT, KW, OP, EOF
    value: object
    pos: int


def tokenize(sql: str) -> list[Token]:
    tokens, pos = [], 0
    while pos < len(sql):
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise SQLError(f"unexpected character {sql[pos]!r} at position {pos}")
        kind = m.lastgroup
        text = m.group()
        if kind == "num":
            tokens.append(Token("NUM", float(text) if "." in text else int(text), pos))
        elif kind == "str":
            tokens.append(Token("STR", text[1:-1].replace("''", "'"), pos))
        elif kind == "qident":
            tokens.append(Token("IDENT", text[1:-1].replace('""', '"'), pos))
        elif kind == "ident":
            up = text.upper()
            tokens.append(Token("KW", up, pos) if up in KEYWORDS else Token("IDENT", text.lower(), pos))
        elif kind == "op":
            tokens.append(Token("OP", "!=" if text == "<>" else text, pos))
        pos = m.end()
    tokens.append(Token("EOF", None, pos))
    return tokens
