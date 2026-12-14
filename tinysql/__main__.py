"""Interactive shell: `python -m tinysql [database.json]`."""
from __future__ import annotations

import sys
import time

from . import SQLError, connect
from .engine import _to_text


def format_table(columns: list[str], rows: list[tuple]) -> str:
    cells = [[("NULL" if v is None else _to_text(v)) for v in row] for row in rows]
    widths = [max([len(c)] + [len(r[i]) for r in cells]) for i, c in enumerate(columns)]
    line = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    out = [line, "| " + " | ".join(c.ljust(w) for c, w in zip(columns, widths)) + " |", line]
    for r in cells:
        out.append("| " + " | ".join(v.ljust(w) for v, w in zip(r, widths)) + " |")
    out.append(line)
    return "\n".join(out)


def main() -> int:
    path = sys.argv[1] if len(sys.argv) > 1 else None
    db = connect(path)
    print(f"tinysql shell ({path or 'in-memory'}). End statements with ';'. Commands: .tables .schema .plan .quit")
    buf = ""
    while True:
        try:
            line = input("   ...> " if buf else "tinysql> ")
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        stripped = line.strip()
        if not buf and stripped.startswith("."):
            if stripped == ".quit":
                return 0
            if stripped == ".tables":
                print("  ".join(sorted(db.tables)))
            elif stripped == ".schema":
                for t in db.tables.values():
                    cols = ", ".join(f"{c.name} {c.type}" + (" PRIMARY KEY" if c.primary_key else "")
                                     for c in t.columns)
                    print(f"CREATE TABLE {t.name} ({cols});")
            elif stripped == ".plan":
                print(db.last_plan or "(no query yet)")
            else:
                print("unknown command")
            continue
        buf += line + "\n"
        if not stripped.endswith(";"):
            continue
        sql, buf = buf, ""
        try:
            start = time.perf_counter()
            res = db.execute(sql)
            ms = (time.perf_counter() - start) * 1000
            if res.columns:
                print(format_table(res.columns, res.rows))
                print(f"{len(res.rows)} row(s) in {ms:.1f} ms")
            elif res.rowcount:
                print(f"{res.rowcount} row(s) affected")
        except SQLError as e:
            print(f"Error: {e}")


if __name__ == "__main__":
    sys.exit(main())
