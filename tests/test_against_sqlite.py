"""Differential testing: run the same SQL on tinysql and SQLite, compare results."""
import math
import sqlite3

import pytest

from tinysql import connect

SCHEMA = """
CREATE TABLE departments (id INTEGER PRIMARY KEY, name TEXT NOT NULL, budget REAL);
CREATE TABLE employees (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, dept_id INTEGER, salary INTEGER,
    title TEXT, manager_id INTEGER
);
INSERT INTO departments VALUES (1, 'Engineering', 1500000.0), (2, 'Sales', 600000.0),
                               (3, 'Marketing', NULL), (4, 'Legal', 250000.5);
INSERT INTO employees VALUES
  (1, 'Ada', 1, 185000, 'CTO', NULL),
  (2, 'Grace', 1, 160000, 'Staff Engineer', 1),
  (3, 'Linus', 1, 140000, 'Engineer', 2),
  (4, 'Margaret', 1, 150000, 'Engineer', 2),
  (5, 'Alan', 2, 90000, 'Account Exec', NULL),
  (6, 'Barbara', 2, 95000, 'Sales Lead', 5),
  (7, 'Dennis', 3, 80000, 'Marketer', NULL),
  (8, 'Ken', NULL, 70000, 'Contractor', NULL),
  (9, 'Edsger', 1, NULL, 'Intern', 3),
  (10, 'Donald', 2, 90000, 'Account Exec', 6);
"""

QUERIES = [
    "SELECT * FROM employees ORDER BY id",
    "SELECT name, salary FROM employees WHERE salary > 100000 ORDER BY salary DESC",
    "SELECT name FROM employees WHERE dept_id IS NULL",
    "SELECT name FROM employees WHERE salary IS NOT NULL AND salary BETWEEN 85000 AND 150000 ORDER BY name",
    "SELECT name FROM employees WHERE title IN ('Engineer', 'CTO') ORDER BY name",
    "SELECT name FROM employees WHERE title NOT IN ('Engineer', 'CTO') ORDER BY name",
    "SELECT name FROM employees WHERE name LIKE 'd%' ORDER BY name",
    "SELECT name FROM employees WHERE name LIKE '_a%' ORDER BY name",
    "SELECT name, salary * 2 + 1 AS doubled FROM employees ORDER BY doubled DESC, name LIMIT 3",
    "SELECT name FROM employees ORDER BY salary DESC LIMIT 2 OFFSET 2",
    "SELECT DISTINCT title FROM employees ORDER BY title",
    "SELECT DISTINCT dept_id FROM employees ORDER BY dept_id",
    "SELECT COUNT(*), COUNT(salary), COUNT(DISTINCT dept_id), SUM(salary), MIN(salary), MAX(salary) FROM employees",
    "SELECT AVG(salary) FROM employees",
    "SELECT dept_id, COUNT(*) AS n, SUM(salary) AS total FROM employees GROUP BY dept_id ORDER BY dept_id",
    "SELECT dept_id, AVG(salary) FROM employees GROUP BY dept_id HAVING COUNT(*) >= 3 ORDER BY dept_id",
    "SELECT title, COUNT(*) FROM employees GROUP BY title ORDER BY COUNT(*) DESC, title",
    "SELECT e.name, d.name FROM employees e JOIN departments d ON e.dept_id = d.id ORDER BY e.id",
    "SELECT e.name, d.name FROM employees e LEFT JOIN departments d ON e.dept_id = d.id ORDER BY e.id",
    "SELECT d.name, COUNT(e.id) AS headcount FROM departments d LEFT JOIN employees e ON e.dept_id = d.id "
    "GROUP BY d.name ORDER BY headcount DESC, d.name",
    "SELECT e.name, m.name FROM employees e JOIN employees m ON e.manager_id = m.id ORDER BY e.name",
    "SELECT e.name, d.name FROM employees e JOIN departments d ON e.dept_id = d.id AND d.budget > 500000 "
    "ORDER BY e.name",
    "SELECT name, CASE WHEN salary >= 150000 THEN 'senior' WHEN salary >= 90000 THEN 'mid' ELSE 'other' END "
    "FROM employees ORDER BY id",
    "SELECT UPPER(name), LOWER(title), LENGTH(name) FROM employees ORDER BY id LIMIT 4",
    "SELECT COALESCE(salary, 0), IFNULL(dept_id, -1) FROM employees ORDER BY id",
    "SELECT SUBSTR(name, 2, 3), ABS(-salary) FROM employees WHERE salary IS NOT NULL ORDER BY id",
    "SELECT 7 / 2, -7 / 2, 7 % 3, 7.0 / 2, 1 / 0, 'a' || 'b' || 1",
    "SELECT name FROM employees WHERE NOT (salary > 100000 OR dept_id = 2) ORDER BY name",
    "SELECT name FROM employees WHERE salary > 100000 AND title = 'Engineer' OR name = 'Ken' ORDER BY name",
    "SELECT name, salary FROM employees ORDER BY salary, name",
    "SELECT dept_id, MAX(salary) - MIN(salary) AS spread FROM employees WHERE dept_id IS NOT NULL "
    "GROUP BY dept_id ORDER BY spread DESC",
    "SELECT name FROM departments WHERE budget IS NULL OR budget < 300000 ORDER BY name",
    "SELECT ROUND(budget / 1000, 1) FROM departments ORDER BY id",
    "SELECT COUNT(*) FROM employees WHERE salary > 1000000",
    "SELECT SUM(salary), AVG(salary), MAX(name) FROM employees WHERE salary > 1000000",
]


def normalise(rows):
    out = []
    for r in rows:
        out.append(tuple(round(v, 6) if isinstance(v, float) and not math.isnan(v) else v for v in r))
    return out


@pytest.fixture(scope="module")
def dbs():
    lite = sqlite3.connect(":memory:")
    lite.executescript(SCHEMA)
    tiny = connect()
    tiny.execute(SCHEMA)
    return tiny, lite


@pytest.mark.parametrize("sql", QUERIES)
def test_matches_sqlite(dbs, sql):
    tiny, lite = dbs
    expected = normalise(lite.execute(sql).fetchall())
    actual = normalise(tiny.query(sql))
    assert actual == expected


def test_mutations_match_sqlite():
    script = SCHEMA + """
    UPDATE employees SET salary = salary + 5000 WHERE dept_id = 2;
    UPDATE employees SET title = 'Senior ' || title WHERE salary > 150000;
    DELETE FROM employees WHERE salary IS NULL OR dept_id = 3;
    INSERT INTO employees (name, dept_id, salary) VALUES ('Barbara L', 1, 120000);
    """
    lite = sqlite3.connect(":memory:")
    lite.executescript(script)
    tiny = connect()
    tiny.execute(script)
    q = "SELECT id, name, dept_id, salary, title FROM employees ORDER BY id"
    assert tiny.query(q) == lite.execute(q).fetchall()
