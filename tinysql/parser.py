"""Recursive-descent SQL parser producing a small AST of dataclasses."""
from __future__ import annotations

from dataclasses import dataclass, field

from .lexer import SQLError, Token, tokenize


# ---- expression nodes ---------------------------------------------------------
@dataclass(frozen=True)
class Lit:
    value: object


@dataclass(frozen=True)
class Col:
    name: str
    table: str | None = None


@dataclass(frozen=True)
class Star:
    table: str | None = None


@dataclass(frozen=True)
class Unary:
    op: str
    expr: object


@dataclass(frozen=True)
class Binary:
    op: str
    left: object
    right: object


@dataclass(frozen=True)
class Func:
    name: str
    args: tuple
    distinct: bool = False
    star: bool = False


@dataclass(frozen=True)
class InList:
    expr: object
    items: tuple
    negated: bool = False


@dataclass(frozen=True)
class Between:
    expr: object
    lo: object
    hi: object
    negated: bool = False


@dataclass(frozen=True)
class IsNull:
    expr: object
    negated: bool = False


@dataclass(frozen=True)
class Case:
    whens: tuple   # ((cond, value), ...)
    default: object


# ---- statements -------------------------------------------------------------
@dataclass
class ColumnDef:
    name: str
    type: str
    primary_key: bool = False
    not_null: bool = False
    unique: bool = False
    default: object = None


@dataclass
class CreateTable:
    name: str
    columns: list[ColumnDef]
    if_not_exists: bool = False


@dataclass
class DropTable:
    name: str
    if_exists: bool = False


@dataclass
class CreateIndex:
    name: str
    table: str
    column: str


@dataclass
class Insert:
    table: str
    columns: list[str] | None
    rows: list[list]


@dataclass
class Join:
    kind: str  # INNER / LEFT
    table: str
    alias: str
    on: object


@dataclass
class Select:
    items: list[tuple[object, str | None]]   # (expr, alias)
    table: str | None = None
    alias: str | None = None
    joins: list[Join] = field(default_factory=list)
    where: object = None
    group_by: list = field(default_factory=list)
    having: object = None
    order_by: list[tuple[object, bool]] = field(default_factory=list)  # (expr, descending)
    limit: object = None
    offset: object = None
    distinct: bool = False


@dataclass
class Update:
    table: str
    assignments: list[tuple[str, object]]
    where: object = None


@dataclass
class Delete:
    table: str
    where: object = None


@dataclass
class TxnStmt:
    action: str  # BEGIN / COMMIT / ROLLBACK


AGGREGATES = {"COUNT", "SUM", "AVG", "MIN", "MAX"}
TYPE_NAMES = {"INT": "INT", "INTEGER": "INT", "REAL": "REAL", "FLOAT": "REAL", "TEXT": "TEXT",
              "VARCHAR": "TEXT", "BOOL": "BOOL", "BOOLEAN": "BOOL"}


class Parser:
    def __init__(self, sql: str):
        self.toks = tokenize(sql)
        self.i = 0

    # ---- helpers -------------------------------------------------------------
    @property
    def cur(self) -> Token:
        return self.toks[self.i]

    def peek(self, k: int = 1) -> Token:
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def advance(self) -> Token:
        t = self.cur
        self.i += 1
        return t

    def at(self, kind: str, value=None) -> bool:
        return self.cur.kind == kind and (value is None or self.cur.value == value)

    def at_kw(self, *words) -> bool:
        return self.cur.kind == "KW" and self.cur.value in words

    def accept(self, kind: str, value=None):
        if self.at(kind, value):
            return self.advance()
        return None

    def expect(self, kind: str, value=None) -> Token:
        if self.at(kind, value):
            return self.advance()
        got = self.cur.value if self.cur.kind != "EOF" else "end of input"
        raise SQLError(f"expected {value or kind} but found {got!r} at position {self.cur.pos}")

    def ident(self) -> str:
        return self.expect("IDENT").value

    # ---- statements ----------------------------------------------------------------
    def parse_all(self) -> list:
        stmts = []
        while not self.at("EOF"):
            if self.accept("OP", ";"):
                continue
            stmts.append(self.statement())
            if not self.at("EOF"):
                self.expect("OP", ";")
        return stmts

    def statement(self):
        if self.at_kw("SELECT"):
            return self.select()
        if self.accept("KW", "INSERT"):
            return self.insert()
        if self.accept("KW", "UPDATE"):
            return self.update()
        if self.accept("KW", "DELETE"):
            self.expect("KW", "FROM")
            table = self.ident()
            where = self.expr() if self.accept("KW", "WHERE") else None
            return Delete(table, where)
        if self.accept("KW", "CREATE"):
            if self.accept("KW", "INDEX"):
                name = self.ident()
                self.expect("KW", "ON")
                table = self.ident()
                self.expect("OP", "(")
                col = self.ident()
                self.expect("OP", ")")
                return CreateIndex(name, table, col)
            self.expect("KW", "TABLE")
            return self.create_table()
        if self.accept("KW", "DROP"):
            self.expect("KW", "TABLE")
            if_exists = bool(self.accept("KW", "IF") and self.expect("KW", "EXISTS"))
            return DropTable(self.ident(), if_exists)
        for kw in ("BEGIN", "COMMIT", "ROLLBACK"):
            if self.accept("KW", kw):
                self.accept("KW", "TRANSACTION")
                return TxnStmt(kw)
        raise SQLError(f"unsupported statement starting with {self.cur.value!r}")

    def create_table(self) -> CreateTable:
        if_not_exists = False
        if self.accept("KW", "IF"):
            self.expect("KW", "NOT")
            self.expect("KW", "EXISTS")
            if_not_exists = True
        name = self.ident()
        self.expect("OP", "(")
        cols = []
        while True:
            cname = self.ident()
            t = self.advance()
            if t.kind != "KW" or t.value not in TYPE_NAMES:
                raise SQLError(f"unknown column type {t.value!r}")
            if self.accept("OP", "("):  # VARCHAR(255)
                self.expect("NUM")
                self.expect("OP", ")")
            col = ColumnDef(cname, TYPE_NAMES[t.value])
            while True:
                if self.accept("KW", "PRIMARY"):
                    self.expect("KW", "KEY")
                    col.primary_key = col.not_null = col.unique = True
                elif self.accept("KW", "NOT"):
                    self.expect("KW", "NULL")
                    col.not_null = True
                elif self.accept("KW", "UNIQUE"):
                    col.unique = True
                elif self.accept("KW", "DEFAULT"):
                    col.default = self.primary()
                else:
                    break
            cols.append(col)
            if not self.accept("OP", ","):
                break
        self.expect("OP", ")")
        return CreateTable(name, cols, if_not_exists)

    def insert(self) -> Insert:
        self.expect("KW", "INTO")
        table = self.ident()
        columns = None
        if self.accept("OP", "("):
            columns = [self.ident()]
            while self.accept("OP", ","):
                columns.append(self.ident())
            self.expect("OP", ")")
        self.expect("KW", "VALUES")
        rows = []
        while True:
            self.expect("OP", "(")
            row = [self.expr()]
            while self.accept("OP", ","):
                row.append(self.expr())
            self.expect("OP", ")")
            rows.append(row)
            if not self.accept("OP", ","):
                break
        return Insert(table, columns, rows)

    def update(self) -> Update:
        table = self.ident()
        self.expect("KW", "SET")
        assigns = []
        while True:
            col = self.ident()
            self.expect("OP", "=")
            assigns.append((col, self.expr()))
            if not self.accept("OP", ","):
                break
        where = self.expr() if self.accept("KW", "WHERE") else None
        return Update(table, assigns, where)

    def select(self) -> Select:
        self.expect("KW", "SELECT")
        s = Select(items=[])
        s.distinct = bool(self.accept("KW", "DISTINCT"))
        while True:
            if self.accept("OP", "*"):
                s.items.append((Star(), None))
            elif self.at("IDENT") and self.peek().value == "." and self.peek(2).value == "*":
                t = self.ident(); self.advance(); self.advance()
                s.items.append((Star(t), None))
            else:
                e = self.expr()
                alias = None
                if self.accept("KW", "AS"):
                    alias = self.ident()
                elif self.at("IDENT"):
                    alias = self.ident()
                s.items.append((e, alias))
            if not self.accept("OP", ","):
                break
        if self.accept("KW", "FROM"):
            s.table = self.ident()
            s.alias = self._table_alias() or s.table
            while self.at_kw("JOIN", "INNER", "LEFT"):
                kind = "INNER"
                if self.accept("KW", "LEFT"):
                    kind = "LEFT"
                    self.accept("KW", "OUTER")
                else:
                    self.accept("KW", "INNER")
                self.expect("KW", "JOIN")
                t = self.ident()
                alias = self._table_alias() or t
                self.expect("KW", "ON")
                s.joins.append(Join(kind, t, alias, self.expr()))
        if self.accept("KW", "WHERE"):
            s.where = self.expr()
        if self.accept("KW", "GROUP"):
            self.expect("KW", "BY")
            s.group_by = [self.expr()]
            while self.accept("OP", ","):
                s.group_by.append(self.expr())
        if self.accept("KW", "HAVING"):
            s.having = self.expr()
        if self.accept("KW", "ORDER"):
            self.expect("KW", "BY")
            while True:
                e = self.expr()
                desc = bool(self.accept("KW", "DESC"))
                if not desc:
                    self.accept("KW", "ASC")
                s.order_by.append((e, desc))
                if not self.accept("OP", ","):
                    break
        if self.accept("KW", "LIMIT"):
            s.limit = self.expr()
            if self.accept("KW", "OFFSET"):
                s.offset = self.expr()
        return s

    def _table_alias(self) -> str | None:
        if self.accept("KW", "AS"):
            return self.ident()
        if self.at("IDENT"):
            return self.ident()
        return None

    # ---- expressions (precedence climbing) -------------------------------------------
    def expr(self):
        return self.or_expr()

    def or_expr(self):
        left = self.and_expr()
        while self.accept("KW", "OR"):
            left = Binary("OR", left, self.and_expr())
        return left

    def and_expr(self):
        left = self.not_expr()
        while self.accept("KW", "AND"):
            left = Binary("AND", left, self.not_expr())
        return left

    def not_expr(self):
        if self.accept("KW", "NOT"):
            return Unary("NOT", self.not_expr())
        return self.comparison()

    def comparison(self):
        left = self.additive()
        while True:
            if self.cur.kind == "OP" and self.cur.value in ("=", "!=", "<", "<=", ">", ">="):
                op = self.advance().value
                left = Binary(op, left, self.additive())
            elif self.accept("KW", "IS"):
                neg = bool(self.accept("KW", "NOT"))
                self.expect("KW", "NULL")
                left = IsNull(left, neg)
            else:
                neg = False
                if self.at_kw("NOT") and self.peek().kind == "KW" and self.peek().value in ("IN", "LIKE", "BETWEEN"):
                    self.advance()
                    neg = True
                if self.accept("KW", "IN"):
                    self.expect("OP", "(")
                    items = [self.expr()]
                    while self.accept("OP", ","):
                        items.append(self.expr())
                    self.expect("OP", ")")
                    left = InList(left, tuple(items), neg)
                elif self.accept("KW", "LIKE"):
                    e = Binary("LIKE", left, self.additive())
                    left = Unary("NOT", e) if neg else e
                elif self.accept("KW", "BETWEEN"):
                    lo = self.additive()
                    self.expect("KW", "AND")
                    left = Between(left, lo, self.additive(), neg)
                else:
                    return left

    def additive(self):
        left = self.term()
        while self.cur.kind == "OP" and self.cur.value in ("+", "-", "||"):
            op = self.advance().value
            left = Binary(op, left, self.term())
        return left

    def term(self):
        left = self.unary()
        while self.cur.kind == "OP" and self.cur.value in ("*", "/", "%"):
            op = self.advance().value
            left = Binary(op, left, self.unary())
        return left

    def unary(self):
        if self.accept("OP", "-"):
            return Unary("-", self.unary())
        return self.primary()

    def primary(self):
        t = self.cur
        if t.kind in ("NUM", "STR"):
            self.advance()
            return Lit(t.value)
        if self.accept("KW", "NULL"):
            return Lit(None)
        if self.accept("KW", "TRUE"):
            return Lit(True)
        if self.accept("KW", "FALSE"):
            return Lit(False)
        if self.accept("OP", "("):
            e = self.expr()
            self.expect("OP", ")")
            return e
        if self.accept("KW", "CASE"):
            whens = []
            while self.accept("KW", "WHEN"):
                cond = self.expr()
                self.expect("KW", "THEN")
                whens.append((cond, self.expr()))
            default = self.expr() if self.accept("KW", "ELSE") else Lit(None)
            self.expect("KW", "END")
            return Case(tuple(whens), default)
        if t.kind == "IDENT":
            name = self.advance().value
            if self.accept("OP", "("):
                fname = name.upper()
                if self.accept("OP", "*"):
                    self.expect("OP", ")")
                    return Func(fname, (), star=True)
                distinct = bool(self.accept("KW", "DISTINCT"))
                args = []
                if not self.at("OP", ")"):
                    args.append(self.expr())
                    while self.accept("OP", ","):
                        args.append(self.expr())
                self.expect("OP", ")")
                return Func(fname, tuple(args), distinct)
            if self.accept("OP", "."):
                return Col(self.ident(), name)
            return Col(name)
        raise SQLError(f"unexpected {t.value if t.kind != 'EOF' else 'end of input'!r} at position {t.pos}")


def parse(sql: str) -> list:
    return Parser(sql).parse_all()
