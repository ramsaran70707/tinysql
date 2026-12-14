# tinysql

A relational database engine written from scratch in Python, with **no dependencies**. It has a hand-written SQL tokenizer and recursive-descent parser, a query executor with **hash joins**, **grouping and aggregates**, **indexes**, **constraints**, **transactions** and JSON persistence. Correctness is checked by **differential testing against SQLite**: the same queries run on both engines and the results must match.

```
$ python -m tinysql company.json
tinysql> SELECT d.name, COUNT(e.id) AS headcount, ROUND(AVG(e.salary), 1) AS avg_salary
   ...>  FROM departments d LEFT JOIN employees e ON e.dept_id = d.id
   ...>  GROUP BY d.name ORDER BY headcount DESC;
+-------------+-----------+------------+
| name        | headcount | avg_salary |
+-------------+-----------+------------+
| Engineering | 5         | 158750.0   |
| Sales       | 3         | 91666.7    |
| Marketing   | 1         | 80000.0    |
| Legal       | 0         | NULL       |
+-------------+-----------+------------+
4 row(s) in 0.4 ms
tinysql> .plan
FULL SCAN departments; HASH JOIN employees
```

## Supported SQL

| Area | Features |
|---|---|
| **DDL** | `CREATE TABLE [IF NOT EXISTS]` with `INT`, `REAL`, `TEXT`, `BOOL`, `VARCHAR(n)`; `PRIMARY KEY` (auto-increment), `NOT NULL`, `UNIQUE`, `DEFAULT`; `DROP TABLE [IF EXISTS]`; `CREATE INDEX` |
| **DML** | `INSERT` (multi-row, column lists), `UPDATE … SET … WHERE`, `DELETE … WHERE` |
| **Queries** | `SELECT [DISTINCT]`, `*` / `t.*`, aliases, `WHERE`, `INNER` / `LEFT JOIN … ON` (including self-joins), `GROUP BY`, `HAVING`, `ORDER BY` (multiple keys, `ASC`/`DESC`, alias or position), `LIMIT … OFFSET` |
| **Expressions** | Arithmetic, `||`, comparisons, `AND`/`OR`/`NOT`, `IN`, `BETWEEN`, `LIKE`, `IS [NOT] NULL`, `CASE WHEN`, and the functions `UPPER`, `LOWER`, `LENGTH`, `ABS`, `ROUND`, `COALESCE`, `IFNULL`, `SUBSTR` |
| **Aggregates** | `COUNT(*)`, `COUNT([DISTINCT] x)`, `SUM`, `AVG`, `MIN`, `MAX` |
| **Transactions** | `BEGIN`, `COMMIT` and `ROLLBACK`; every statement is also atomic on its own |

## How it works

```
SQL text ──► lexer.py ──► tokens ──► parser.py ──► AST ──► engine.py ──► Result
```

- **Parsing**: a precedence-climbing expression parser handles `OR` < `AND` < `NOT` < comparisons < `+ - ||` < `* / %` < unary, plus `IN` / `BETWEEN` / `LIKE` / `IS NULL` postfix forms.
- **Three-valued logic**: `NULL` propagates through comparisons and arithmetic, `AND`/`OR` follow SQL's truth tables, and `WHERE` keeps only rows that are `TRUE`, so `x NOT IN (1, NULL)` behaves correctly.
- **Access paths**: when `WHERE` has a `column = constant` conjunct on an indexed or `UNIQUE` column, the executor uses a **hash-index lookup** instead of a full scan. Indexes are rebuilt lazily after writes.
- **Joins**: an equi-join `ON a.x = b.y` becomes a **hash join** (build on the right table, probe with the left). Other conditions fall back to nested loops. `LEFT JOIN` pads unmatched rows with `NULL`s.
- **Execution order** follows the SQL standard: `FROM`/`JOIN` → `WHERE` → `GROUP BY` → `HAVING` → `SELECT` → `DISTINCT` → `ORDER BY` → `LIMIT`.
- **SQLite-compatible semantics**: integer division truncates toward zero, `x / 0` gives `NULL`, `NULL`s sort first, and mixed types order as NULL < numbers < text.
- **Durability**: each committed write is saved to JSON atomically (temp file and rename). Uncommitted transactions are never written.

`db.last_plan` (or `.plan` in the shell) shows which access path was chosen.

## Use it as a library

```python
import tinysql

db = tinysql.connect("shop.json")      # or connect() for in-memory
db.execute("CREATE TABLE items (id INT PRIMARY KEY, name TEXT, price REAL)")
db.execute("INSERT INTO items (name, price) VALUES ('pen', 1.5), ('book', 12)")
print(db.query("SELECT name FROM items WHERE price > 5"))   # [('book',)]
```

## Tests

```bash
pip install -e ".[dev]"
pytest -v
```

- **36 differential queries plus a mutation script** are run on both tinysql and SQLite (`sqlite3` from the standard library), and results must be identical. They cover joins and self-joins, `LEFT JOIN` with aggregates, `HAVING`, `DISTINCT`, `CASE`, `NULL` handling, `LIKE` patterns, integer division and empty-set aggregates.
- Engine tests cover constraints, statement atomicity, transactions, index and hash-join plan selection, index correctness after updates, persistence, and quoted identifiers.

## Ideas for extension

Subqueries, a B-tree index for range scans, a cost-based join order, and write-ahead logging.

## License

MIT
