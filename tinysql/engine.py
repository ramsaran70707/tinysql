"""Query execution: storage, constraints, indexes, joins, grouping, transactions."""
from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass, field
from functools import cmp_to_key

from . import parser as P
from .lexer import SQLError


@dataclass
class Result:
    columns: list[str]
    rows: list[tuple]
    rowcount: int = 0

    def __iter__(self):
        return iter(self.rows)

    def scalar(self):
        return self.rows[0][0] if self.rows else None


@dataclass
class Table:
    name: str
    columns: list[P.ColumnDef]
    rows: list[list] = field(default_factory=list)
    indexes: dict[str, str] = field(default_factory=dict)  # index name -> column
    next_id: int = 1
    _index_cache: dict = field(default_factory=dict, repr=False)

    def col_index(self, name: str) -> int:
        for i, c in enumerate(self.columns):
            if c.name == name:
                return i
        raise SQLError(f"no such column: {self.name}.{name}")

    def lookup(self, column: str, value) -> list[int]:
        """Hash-index lookup: row positions where column == value."""
        if column not in self._index_cache:
            ci = self.col_index(column)
            idx: dict = {}
            for pos, row in enumerate(self.rows):
                idx.setdefault(_hashable(row[ci]), []).append(pos)
            self._index_cache[column] = idx
        return self._index_cache[column].get(_hashable(value), [])

    def invalidate(self) -> None:
        self._index_cache.clear()


def _hashable(v):
    # 1 and 1.0 compare equal in SQL; normalise floats with integer value.
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


# ---- value semantics (modelled on SQLite) -----------------------------------------
def _type_rank(v) -> int:
    if v is None:
        return 0
    if isinstance(v, (int, float)):
        return 1
    return 2


def compare(a, b) -> int:
    ra, rb = _type_rank(a), _type_rank(b)
    if ra != rb:
        return -1 if ra < rb else 1
    if a is None:
        return 0
    return -1 if a < b else (1 if a > b else 0)


def coerce(value, col: P.ColumnDef):
    if value is None:
        return None
    if isinstance(value, bool):
        value = int(value)
    t = col.type
    try:
        if t in ("INT", "BOOL"):
            if isinstance(value, float) and value.is_integer():
                return int(value)
            if isinstance(value, str):
                f = float(value)
                return int(f) if f.is_integer() else f
            return value
        if t == "REAL":
            return float(value) if isinstance(value, (int, float)) or _is_number(value) else value
        if t == "TEXT":
            if isinstance(value, float) and value.is_integer():
                return f"{value:.1f}"
            return str(value)
    except ValueError:
        return value
    return value


def _is_number(s) -> bool:
    try:
        float(s)
        return True
    except (TypeError, ValueError):
        return False


def _like(value, pattern) -> bool | None:
    if value is None or pattern is None:
        return None
    regex = "".join(".*" if ch == "%" else "." if ch == "_" else re.escape(ch) for ch in str(pattern))
    return re.fullmatch(regex, str(value), re.IGNORECASE | re.DOTALL) is not None


def _arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "||":
        return _to_text(a) + _to_text(b)
    if isinstance(a, str) or isinstance(b, str):
        a, b = _num(a), _num(b)
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op in ("/", "%"):
        if b == 0:
            return None  # SQLite returns NULL on division by zero
        if isinstance(a, int) and isinstance(b, int):
            q = abs(a) // abs(b) * (1 if (a >= 0) == (b >= 0) else -1)  # truncate toward zero
            return q if op == "/" else a - b * q
        return a / b if op == "/" else a % b
    raise SQLError(f"unknown operator {op}")


def _num(v):
    if isinstance(v, (int, float)):
        return v
    try:
        f = float(v)
        return int(f) if f.is_integer() and "." not in str(v) else f
    except (TypeError, ValueError):
        return 0


def _to_text(v) -> str:
    if isinstance(v, float) and v.is_integer():
        return f"{v:.1f}"
    return str(v)


def _truth(v) -> bool | None:
    if v is None:
        return None
    return bool(v)


SCALAR_FUNCS = {
    "UPPER": lambda s: None if s is None else str(s).upper(),
    "LOWER": lambda s: None if s is None else str(s).lower(),
    "LENGTH": lambda s: None if s is None else len(_to_text(s)),
    "ABS": lambda x: None if x is None else abs(x),
    "ROUND": lambda x, n=0: None if x is None else float(round(x, int(n))),
    "COALESCE": lambda *a: next((x for x in a if x is not None), None),
    "IFNULL": lambda a, b: a if a is not None else b,
    "SUBSTR": lambda s, start, n=None: None if s is None else
        str(s)[max(start - 1, 0):(None if n is None else max(start - 1, 0) + n)],
}


# ---- row context for expression evaluation ------------------------------------------------
class Scope:
    """Maps (alias, column) to values for one joined row."""

    def __init__(self, tables: list[tuple[str, Table]]):
        self.tables = tables
        self.unqualified: dict[str, list[tuple[int, int]]] = {}
        self.qualified: dict[tuple[str, str], tuple[int, int]] = {}
        for ti, (alias, t) in enumerate(tables):
            for ci, c in enumerate(t.columns):
                self.unqualified.setdefault(c.name, []).append((ti, ci))
                self.qualified[(alias, c.name)] = (ti, ci)

    def locate(self, col: P.Col) -> tuple[int, int]:
        if col.table:
            loc = self.qualified.get((col.table, col.name))
            if loc is None:
                raise SQLError(f"no such column: {col.table}.{col.name}")
            return loc
        locs = self.unqualified.get(col.name)
        if not locs:
            raise SQLError(f"no such column: {col.name}")
        if len(locs) > 1:
            raise SQLError(f"ambiguous column name: {col.name}")
        return locs[0]


class Database:
    def __init__(self, path: str | None = None):
        self.path = path
        self.tables: dict[str, Table] = {}
        self._snapshot: dict[str, Table] | None = None
        self.last_plan: str = ""
        if path and os.path.exists(path):
            self._load()

    # ---- persistence -----------------------------------------------------------------
    def _load(self) -> None:
        with open(self.path) as f:
            raw = json.load(f)
        for name, t in raw.items():
            cols = [P.ColumnDef(**c) for c in t["columns"]]
            self.tables[name] = Table(name, cols, t["rows"], t.get("indexes", {}), t.get("next_id", 1))

    def _save(self) -> None:
        if not self.path or self._snapshot is not None:
            return
        raw = {n: {"columns": [vars(c) for c in t.columns], "rows": t.rows,
                   "indexes": t.indexes, "next_id": t.next_id} for n, t in self.tables.items()}
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(raw, f)
        os.replace(tmp, self.path)

    # ---- entry point --------------------------------------------------------------------
    def execute(self, sql: str) -> Result:
        result = Result([], [])
        for stmt in P.parse(sql):
            result = self._exec(stmt)
        return result

    def query(self, sql: str) -> list[tuple]:
        return self.execute(sql).rows

    def _exec(self, s) -> Result:
        handler = getattr(self, "_exec_" + type(s).__name__)
        if isinstance(s, (P.Select, P.TxnStmt)):
            return handler(s)
        # Statement-level atomicity: a failing write leaves no partial changes.
        backup = copy.deepcopy(self.tables)
        try:
            res = handler(s)
        except Exception:
            self.tables = backup
            raise
        self._save()
        return res

    def _table(self, name: str) -> Table:
        t = self.tables.get(name)
        if t is None:
            raise SQLError(f"no such table: {name}")
        return t

    # ---- DDL --------------------------------------------------------------------------------
    def _exec_CreateTable(self, s: P.CreateTable) -> Result:
        if s.name in self.tables:
            if s.if_not_exists:
                return Result([], [])
            raise SQLError(f"table {s.name} already exists")
        names = [c.name for c in s.columns]
        if len(set(names)) != len(names):
            raise SQLError("duplicate column name")
        if sum(c.primary_key for c in s.columns) > 1:
            raise SQLError("only one PRIMARY KEY column is supported")
        for c in s.columns:
            if isinstance(c.default, P.Lit):
                c.default = c.default.value
        self.tables[s.name] = Table(s.name, s.columns)
        return Result([], [])

    def _exec_DropTable(self, s: P.DropTable) -> Result:
        if s.name not in self.tables:
            if s.if_exists:
                return Result([], [])
            raise SQLError(f"no such table: {s.name}")
        del self.tables[s.name]
        return Result([], [])

    def _exec_CreateIndex(self, s: P.CreateIndex) -> Result:
        t = self._table(s.table)
        t.col_index(s.column)
        if s.name in t.indexes:
            raise SQLError(f"index {s.name} already exists")
        t.indexes[s.name] = s.column
        return Result([], [])

    def _exec_TxnStmt(self, s: P.TxnStmt) -> Result:
        if s.action == "BEGIN":
            if self._snapshot is not None:
                raise SQLError("cannot start a transaction within a transaction")
            self._snapshot = copy.deepcopy(self.tables)
        elif self._snapshot is None:
            raise SQLError(f"cannot {s.action.lower()}: no transaction is active")
        elif s.action == "ROLLBACK":
            self.tables, self._snapshot = self._snapshot, None
        else:
            self._snapshot = None
            self._save()
        return Result([], [])

    # ---- DML ---------------------------------------------------------------------------------
    def _check_row(self, t: Table, row: list, skip: int | None = None) -> None:
        for ci, c in enumerate(t.columns):
            if c.not_null and row[ci] is None:
                raise SQLError(f"NOT NULL constraint failed: {t.name}.{c.name}")
            if c.unique and row[ci] is not None:
                for pos in t.lookup(c.name, row[ci]):
                    if pos != skip:
                        raise SQLError(f"UNIQUE constraint failed: {t.name}.{c.name}")

    def _exec_Insert(self, s: P.Insert) -> Result:
        t = self._table(s.table)
        cols = s.columns or [c.name for c in t.columns]
        idxs = [t.col_index(c) for c in cols]
        empty = Scope([])
        for values in s.rows:
            if len(values) != len(cols):
                raise SQLError(f"{len(values)} values for {len(cols)} columns")
            row = [c.default for c in t.columns]
            for ci, expr in zip(idxs, values):
                row[ci] = self._eval(expr, empty, ())
            for ci, c in enumerate(t.columns):
                if c.primary_key and c.type == "INT" and row[ci] is None:
                    row[ci] = t.next_id  # auto-increment, like SQLite's INTEGER PRIMARY KEY
                row[ci] = coerce(row[ci], c)
                if c.primary_key and c.type == "INT" and isinstance(row[ci], int):
                    t.next_id = max(t.next_id, row[ci] + 1)
            self._check_row(t, row)
            t.rows.append(row)
            t.invalidate()
        return Result([], [], rowcount=len(s.rows))

    def _matching(self, t: Table, where) -> list[int]:
        scope = Scope([(t.name, t)])
        return [i for i in self._candidates(t, t.name, where)
                if where is None or self._eval(where, scope, (t.rows[i],))]

    def _exec_Update(self, s: P.Update) -> Result:
        t = self._table(s.table)
        scope = Scope([(t.name, t)])
        targets = [(t.col_index(c), e) for c, e in s.assignments]
        positions = self._matching(t, s.where)
        new_rows = {}
        for pos in positions:
            row = list(t.rows[pos])
            for ci, e in targets:
                row[ci] = coerce(self._eval(e, scope, (t.rows[pos],)), t.columns[ci])
            new_rows[pos] = row
        for pos, row in new_rows.items():
            t.rows[pos] = row
            t.invalidate()
            self._check_row(t, row, skip=pos)
        return Result([], [], rowcount=len(positions))

    def _exec_Delete(self, s: P.Delete) -> Result:
        t = self._table(s.table)
        doomed = set(self._matching(t, s.where))
        t.rows = [r for i, r in enumerate(t.rows) if i not in doomed]
        t.invalidate()
        return Result([], [], rowcount=len(doomed))

    # ---- access paths ---------------------------------------------------------------------------
    def _candidates(self, t: Table, alias: str, where) -> list[int]:
        """Use an index for `col = constant` conjuncts in WHERE; otherwise scan."""
        indexed = set(t.indexes.values()) | {c.name for c in t.columns if c.unique}
        for conj in _conjuncts(where):
            if isinstance(conj, P.Binary) and conj.op == "=":
                for col, lit in ((conj.left, conj.right), (conj.right, conj.left)):
                    if (isinstance(col, P.Col) and isinstance(lit, P.Lit) and col.name in indexed
                            and col.table in (None, alias)):
                        self.last_plan = f"INDEX LOOKUP {t.name}.{col.name}"
                        return list(t.lookup(col.name, lit.value))
        self.last_plan = f"FULL SCAN {t.name}"
        return list(range(len(t.rows)))

    # ---- SELECT ----------------------------------------------------------------------------------
    def _exec_Select(self, s: P.Select) -> Result:
        # 1. FROM / JOIN -> list of row tuples (one entry per table)
        if s.table is None:
            sources, rows = [], [()]
        else:
            base = self._table(s.table)
            sources = [(s.alias, base)]
            base_where = s.where if not s.joins else None
            rows = [(base.rows[i],) for i in self._candidates(base, s.alias, base_where)]
            for j in s.joins:
                rows, sources = self._join(rows, sources, j)
        scope = Scope(sources)

        # 2. WHERE
        if s.where is not None:
            rows = [r for r in rows if self._eval(s.where, scope, r)]

        # 3. expand * into columns
        items: list[tuple[object, str]] = []
        for e, alias in s.items:
            if isinstance(e, P.Star):
                for a, t in sources:
                    if e.table in (None, a):
                        items += [(P.Col(c.name, a), c.name) for c in t.columns]
                if e.table and not any(a == e.table for a, _ in sources):
                    raise SQLError(f"no such table: {e.table}")
            else:
                items.append((e, alias or _default_name(e)))
        names = [n for _, n in items]

        # 4. GROUP BY / aggregates -> list of groups (each a list of rows)
        aggregate = bool(s.group_by) or any(_has_agg(e) for e, _ in items) or _has_agg(s.having)
        if aggregate:
            groups: dict = {}
            for r in rows:
                key = tuple(_hashable(self._eval(g, scope, r)) for g in s.group_by)
                groups.setdefault(key, []).append(r)
            units = list(groups.values()) if s.group_by else [rows]
            if s.having is not None:
                units = [g for g in units if self._eval(s.having, scope, g[0] if g else None, g)]
        else:
            units = [[r] for r in rows]

        # 5. project + compute ORDER BY keys
        alias_map = {n: e for e, n in items}
        out = []
        for g in units:
            first = g[0] if g else None
            values = tuple(self._eval(e, scope, first, g if aggregate else None) for e, _ in items)
            keys = []
            for e, _desc in s.order_by:
                if isinstance(e, P.Lit) and isinstance(e.value, int):  # ORDER BY 2
                    keys.append(values[e.value - 1])
                elif isinstance(e, P.Col) and e.table is None and e.name in alias_map and \
                        e.name not in scope.unqualified:
                    keys.append(values[names.index(e.name)])
                else:
                    keys.append(self._eval(e, scope, first, g if aggregate else None))
            out.append((values, keys))

        # 6. DISTINCT, ORDER BY, LIMIT/OFFSET
        if s.distinct:
            seen, uniq = set(), []
            for v, k in out:
                h = tuple(_hashable(x) for x in v)
                if h not in seen:
                    seen.add(h)
                    uniq.append((v, k))
            out = uniq
        if s.order_by:
            def cmp(a, b):
                for (ka, kb, (_, desc)) in zip(a[1], b[1], s.order_by):
                    c = compare(ka, kb)
                    if c:
                        return -c if desc else c
                return 0
            out.sort(key=cmp_to_key(cmp))
        result_rows = [v for v, _ in out]
        empty = Scope([])
        offset = self._eval(s.offset, empty, ()) if s.offset is not None else 0
        if s.limit is not None:
            limit = self._eval(s.limit, empty, ())
            result_rows = result_rows[offset:offset + limit] if limit >= 0 else result_rows[offset:]
        elif offset:
            result_rows = result_rows[offset:]
        return Result(names, result_rows, rowcount=len(result_rows))

    def _join(self, rows, sources, j: P.Join):
        right = self._table(j.table)
        new_sources = sources + [(j.alias, right)]
        scope = Scope(new_sources)
        null_row = [None] * len(right.columns)
        out = []
        # Hash join when ON is `left_col = right_col`; otherwise nested loops.
        eq = None
        if isinstance(j.on, P.Binary) and j.on.op == "=" and all(isinstance(x, P.Col) for x in (j.on.left, j.on.right)):
            a, b = scope.locate(j.on.left), scope.locate(j.on.right)
            rt = len(sources)
            if a[0] == rt and b[0] < rt:
                eq = (b, a[1])
            elif b[0] == rt and a[0] < rt:
                eq = (a, b[1])
        if eq:
            (lt, lc), rc = eq
            table: dict = {}
            for rrow in right.rows:
                if rrow[rc] is not None:
                    table.setdefault(_hashable(rrow[rc]), []).append(rrow)
            self.last_plan += f"; HASH JOIN {j.table}"
            for r in rows:
                key = r[lt][lc] if r[lt] is not None else None
                matches = table.get(_hashable(key), []) if key is not None else []
                out += [r + (m,) for m in matches]
                if not matches and j.kind == "LEFT":
                    out.append(r + (null_row,))
        else:
            self.last_plan += f"; NESTED LOOP {j.table}"
            for r in rows:
                matched = False
                for rrow in right.rows:
                    if self._eval(j.on, scope, r + (rrow,)):
                        out.append(r + (rrow,))
                        matched = True
                if not matched and j.kind == "LEFT":
                    out.append(r + (null_row,))
        return out, new_sources

    # ---- expression evaluation ---------------------------------------------------------------------
    def _eval(self, e, scope: Scope, row, group=None):
        if isinstance(e, P.Lit):
            return e.value
        if isinstance(e, P.Col):
            ti, ci = scope.locate(e)
            if row is None or row[ti] is None:
                return None
            return row[ti][ci]
        if isinstance(e, P.Binary):
            if e.op in ("AND", "OR"):
                a = _truth(self._eval(e.left, scope, row, group))
                if e.op == "AND" and a is False:
                    return False
                if e.op == "OR" and a is True:
                    return True
                b = _truth(self._eval(e.right, scope, row, group))
                if e.op == "AND":
                    return False if b is False else (None if None in (a, b) else True)
                return True if b is True else (None if None in (a, b) else False)
            a = self._eval(e.left, scope, row, group)
            b = self._eval(e.right, scope, row, group)
            if e.op == "LIKE":
                return _like(a, b)
            if e.op in ("=", "!=", "<", "<=", ">", ">="):
                if a is None or b is None:
                    return None
                c = compare(a, b)
                return {"=": c == 0, "!=": c != 0, "<": c < 0, "<=": c <= 0, ">": c > 0, ">=": c >= 0}[e.op]
            return _arith(e.op, a, b)
        if isinstance(e, P.Unary):
            v = self._eval(e.expr, scope, row, group)
            if e.op == "NOT":
                t = _truth(v)
                return None if t is None else not t
            return None if v is None else -v
        if isinstance(e, P.IsNull):
            v = self._eval(e.expr, scope, row, group)
            return (v is not None) if e.negated else (v is None)
        if isinstance(e, P.InList):
            v = self._eval(e.expr, scope, row, group)
            if v is None:
                return None
            vals = [self._eval(x, scope, row, group) for x in e.items]
            found = any(x is not None and compare(v, x) == 0 for x in vals)
            if not found and None in vals:
                return None
            return not found if e.negated else found
        if isinstance(e, P.Between):
            v, lo, hi = (self._eval(x, scope, row, group) for x in (e.expr, e.lo, e.hi))
            if None in (v, lo, hi):
                return None
            inside = compare(lo, v) <= 0 <= compare(hi, v)
            return not inside if e.negated else inside
        if isinstance(e, P.Case):
            for cond, val in e.whens:
                if _truth(self._eval(cond, scope, row, group)):
                    return self._eval(val, scope, row, group)
            return self._eval(e.default, scope, row, group)
        if isinstance(e, P.Func):
            if e.name in P.AGGREGATES:
                if group is None:
                    raise SQLError(f"misuse of aggregate function {e.name}()")
                return self._aggregate(e, scope, group)
            fn = SCALAR_FUNCS.get(e.name)
            if fn is None:
                raise SQLError(f"no such function: {e.name}")
            try:
                return fn(*[self._eval(a, scope, row, group) for a in e.args])
            except TypeError:
                raise SQLError(f"wrong number of arguments to function {e.name}()")
        raise SQLError(f"cannot evaluate {e!r}")

    def _aggregate(self, f: P.Func, scope: Scope, group: list):
        if f.star:
            if f.name != "COUNT":
                raise SQLError(f"{f.name}(*) is not valid")
            return len(group)
        if len(f.args) != 1:
            raise SQLError(f"{f.name}() takes exactly one argument")
        vals = [self._eval(f.args[0], scope, r) for r in group]
        vals = [v for v in vals if v is not None]
        if f.distinct:
            seen, uniq = set(), []
            for v in vals:
                if _hashable(v) not in seen:
                    seen.add(_hashable(v))
                    uniq.append(v)
            vals = uniq
        if f.name == "COUNT":
            return len(vals)
        if not vals:
            return None
        if f.name == "SUM":
            return sum(_num(v) for v in vals)
        if f.name == "AVG":
            return sum(_num(v) for v in vals) / len(vals)
        key = cmp_to_key(compare)
        return min(vals, key=key) if f.name == "MIN" else max(vals, key=key)


def _conjuncts(e) -> list:
    if e is None:
        return []
    if isinstance(e, P.Binary) and e.op == "AND":
        return _conjuncts(e.left) + _conjuncts(e.right)
    return [e]


def _has_agg(e) -> bool:
    if e is None:
        return False
    if isinstance(e, P.Func):
        return e.name in P.AGGREGATES or any(_has_agg(a) for a in e.args)
    if isinstance(e, (P.Binary,)):
        return _has_agg(e.left) or _has_agg(e.right)
    if isinstance(e, P.Unary):
        return _has_agg(e.expr)
    if isinstance(e, P.Case):
        return any(_has_agg(c) or _has_agg(v) for c, v in e.whens) or _has_agg(e.default)
    if isinstance(e, (P.IsNull,)):
        return _has_agg(e.expr)
    if isinstance(e, P.InList):
        return _has_agg(e.expr) or any(_has_agg(i) for i in e.items)
    if isinstance(e, P.Between):
        return any(_has_agg(x) for x in (e.expr, e.lo, e.hi))
    return False


def _default_name(e) -> str:
    if isinstance(e, P.Col):
        return e.name
    if isinstance(e, P.Func):
        inner = "*" if e.star else ", ".join(_default_name(a) for a in e.args)
        return f"{e.name.lower()}({inner})"
    if isinstance(e, P.Lit):
        return repr(e.value) if isinstance(e.value, str) else str(e.value)
    return "expr"
