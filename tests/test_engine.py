import pytest

from tinysql import SQLError, connect


@pytest.fixture
def db():
    d = connect()
    d.execute("""
        CREATE TABLE users (id INT PRIMARY KEY, email TEXT UNIQUE NOT NULL, age INT, active BOOL DEFAULT TRUE);
        INSERT INTO users (email, age) VALUES ('a@x.io', 30), ('b@x.io', 25), ('c@x.io', NULL);
    """)
    return d


def test_autoincrement_and_defaults(db):
    assert db.query("SELECT id, email, active FROM users ORDER BY id") == [
        (1, "a@x.io", 1), (2, "b@x.io", 1), (3, "c@x.io", 1)]
    db.execute("INSERT INTO users (id, email) VALUES (10, 'z@x.io')")
    db.execute("INSERT INTO users (email) VALUES ('next@x.io')")
    assert db.execute("SELECT MAX(id) FROM users").scalar() == 11


@pytest.mark.parametrize("sql,msg", [
    ("INSERT INTO users (email) VALUES ('a@x.io')", "UNIQUE"),
    ("INSERT INTO users (age) VALUES (5)", "NOT NULL"),
    ("INSERT INTO users (id, email) VALUES (1, 'dup@x.io')", "UNIQUE"),
    ("UPDATE users SET email = 'a@x.io' WHERE id = 2", "UNIQUE"),
    ("SELECT nope FROM users", "no such column"),
    ("SELECT * FROM nope", "no such table"),
    ("SELECT id FROM users u JOIN users v ON u.id = v.id", "ambiguous"),
    ("SELECT * FROM users WHERE", "end of input"),
    ("CREATE TABLE users (x INT)", "already exists"),
    ("SELECT FOO(1)", "no such function"),
])
def test_errors(db, sql, msg):
    with pytest.raises(SQLError, match=msg):
        db.execute(sql)


def test_failed_statement_is_atomic(db):
    with pytest.raises(SQLError):
        db.execute("INSERT INTO users (email) VALUES ('new1@x.io'), ('a@x.io')")  # 2nd row violates UNIQUE
    assert db.execute("SELECT COUNT(*) FROM users").scalar() == 3


def test_transactions(db):
    db.execute("BEGIN")
    db.execute("DELETE FROM users")
    assert db.execute("SELECT COUNT(*) FROM users").scalar() == 0
    db.execute("ROLLBACK")
    assert db.execute("SELECT COUNT(*) FROM users").scalar() == 3
    db.execute("BEGIN; UPDATE users SET age = 99 WHERE id = 1; COMMIT")
    assert db.execute("SELECT age FROM users WHERE id = 1").scalar() == 99
    with pytest.raises(SQLError, match="no transaction"):
        db.execute("COMMIT")


def test_index_is_used_for_equality(db):
    db.execute("CREATE INDEX idx_age ON users (age)")
    db.query("SELECT * FROM users WHERE age = 25")
    assert db.last_plan == "INDEX LOOKUP users.age"
    db.query("SELECT * FROM users WHERE age > 25")
    assert db.last_plan == "FULL SCAN users"
    db.query("SELECT * FROM users WHERE email = 'b@x.io' AND age = 25")  # UNIQUE columns are indexed too
    assert db.last_plan.startswith("INDEX LOOKUP")
    # Index stays correct after writes
    db.execute("UPDATE users SET age = 25 WHERE id = 3")
    assert [r[0] for r in db.query("SELECT id FROM users WHERE age = 25 ORDER BY id")] == [2, 3]


def test_hash_join_plan(db):
    db.execute("CREATE TABLE orders (id INT PRIMARY KEY, user_id INT, total REAL)")
    db.execute("INSERT INTO orders (user_id, total) VALUES (1, 9.5), (1, 20), (2, 5)")
    rows = db.query("SELECT u.email, SUM(o.total) FROM users u JOIN orders o ON o.user_id = u.id "
                    "GROUP BY u.email ORDER BY u.email")
    assert rows == [("a@x.io", 29.5), ("b@x.io", 5.0)]
    assert "HASH JOIN orders" in db.last_plan


def test_persistence(tmp_path):
    path = str(tmp_path / "data.json")
    db = connect(path)
    db.execute("CREATE TABLE t (id INT PRIMARY KEY, v TEXT); INSERT INTO t (v) VALUES ('x'), ('y')")
    db.execute("CREATE INDEX t_v ON t (v)")
    reopened = connect(path)
    assert reopened.query("SELECT id, v FROM t ORDER BY id") == [(1, "x"), (2, "y")]
    reopened.execute("INSERT INTO t (v) VALUES ('z')")
    assert reopened.execute("SELECT MAX(id) FROM t").scalar() == 3


def test_uncommitted_transaction_is_not_persisted(tmp_path):
    path = str(tmp_path / "data.json")
    db = connect(path)
    db.execute("CREATE TABLE t (v INT)")
    db.execute("BEGIN; INSERT INTO t VALUES (1)")
    assert connect(path).query("SELECT COUNT(*) FROM t") == [(0,)]
    db.execute("COMMIT")
    assert connect(path).query("SELECT COUNT(*) FROM t") == [(1,)]


def test_quoted_identifiers_and_comments(db):
    db.execute('CREATE TABLE "select" ("from" INT) -- a comment')
    db.execute('INSERT INTO "select" VALUES (1)')
    assert db.query('SELECT "from" FROM "select"') == [(1,)]
