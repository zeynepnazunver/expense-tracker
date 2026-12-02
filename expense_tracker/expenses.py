import argparse
import sqlite3
import sys
from datetime import date
from pathlib import Path

DB_PATH = Path(__file__).with_name("expenses.db")
WARN_RATIO = 0.8
OVER_BUDGET = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS categories (
    id             INTEGER PRIMARY KEY,
    name           TEXT NOT NULL UNIQUE COLLATE NOCASE,
    monthly_budget INTEGER NOT NULL CHECK (monthly_budget > 0)
);
CREATE TABLE IF NOT EXISTS expenses (
    id          INTEGER PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES categories(id),
    amount      INTEGER NOT NULL CHECK (amount > 0),
    description TEXT NOT NULL,
    spent_on    TEXT NOT NULL
);
"""


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def to_kurus(text):
    try:
        value = round(float(text.replace(",", ".")) * 100)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a valid amount: {text}")
    if value <= 0:
        raise argparse.ArgumentTypeError("amount must be greater than 0")
    return value


def tl(kurus):
    return f"{kurus / 100:,.2f} TL"


def alert(message, next_step=None):
    print(f"⚠  ALERT: {message}")
    if next_step:
        print(f"→  Next step: {next_step}")


def month_of(day):
    return day.isoformat()[:7]


def find_category(conn, name):
    return conn.execute("SELECT * FROM categories WHERE name = ?", (name,)).fetchone()


def month_total(conn, category_id, month, exclude_expense_id=None):
    row = conn.execute(
        """SELECT COALESCE(SUM(amount), 0) FROM expenses
           WHERE category_id = ? AND substr(spent_on, 1, 7) = ? AND id IS NOT ?""",
        (category_id, month, exclude_expense_id),
    ).fetchone()
    return row[0]


def check_budget(conn, category, amount, month, exclude_expense_id=None):
    new_total = month_total(conn, category["id"], month, exclude_expense_id) + amount
    budget = category["monthly_budget"]
    if new_total > budget:
        return "over", new_total
    if new_total > budget * WARN_RATIO:
        return "warn", new_total
    return "ok", new_total


def report_rule(category, status, new_total, month):
    budget = category["monthly_budget"]
    pct = new_total * 100 // budget
    if status == "warn":
        alert(f"'{category['name']}' is at {pct}% of its {month} budget "
              f"({tl(new_total)} / {tl(budget)}). {tl(budget - new_total)} left.")


def cmd_seed(conn, args):
    if conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]:
        print("Database already has data; nothing added.")
        return
    with conn:
        conn.executemany(
            "INSERT INTO categories (name, monthly_budget) VALUES (?, ?)",
            [("Food", 400000), ("Transport", 100000), ("Entertainment", 80000)],
        )
    print("Sample categories added: Food 4,000 TL, Transport 1,000 TL, Entertainment 800 TL.")


def cmd_add_category(conn, args):
    try:
        with conn:
            conn.execute("INSERT INTO categories (name, monthly_budget) VALUES (?, ?)",
                         (args.name, args.budget))
    except sqlite3.IntegrityError:
        alert(f"category '{args.name}' already exists.",
              f"change its budget: python3 expenses.py set-budget {args.name} <amount>")
        return 1
    print(f"Category '{args.name}' added with monthly budget {tl(args.budget)}.")


def cmd_set_budget(conn, args):
    with conn:
        cur = conn.execute("UPDATE categories SET monthly_budget = ? WHERE name = ?",
                           (args.budget, args.name))
    if cur.rowcount == 0:
        alert(f"no category '{args.name}'.", "python3 expenses.py categories")
        return 1
    print(f"Budget for '{args.name}' set to {tl(args.budget)}.")


def cmd_categories(conn, args):
    month = month_of(args.today)
    rows = conn.execute("SELECT * FROM categories ORDER BY name").fetchall()
    print(f"Budgets for {month}:")
    for c in rows:
        spent = month_total(conn, c["id"], month)
        pct = spent * 100 // c["monthly_budget"]
        bar = "#" * min(pct // 10, 10) + "." * (10 - min(pct // 10, 10))
        flag = "  OVER" if pct > 100 else ("  !" if pct > WARN_RATIO * 100 else "")
        print(f"  {c['name']:<14} [{bar}] {pct:>3}%  "
              f"{tl(spent):>14} / {tl(c['monthly_budget'])}{flag}")


def cmd_add(conn, args):
    category = find_category(conn, args.category)
    if not category:
        alert(f"no category '{args.category}'.",
              f"create it: python3 expenses.py add-category {args.category} <budget>")
        return 1
    month = month_of(args.today)
    status, new_total = check_budget(conn, category, args.amount, month)
    if status == "over" and not args.force:
        budget = category["monthly_budget"]
        alert(f"{tl(args.amount)} would put '{category['name']}' at {tl(new_total)}, "
              f"over its {month} budget of {tl(budget)} by {tl(new_total - budget)}. "
              f"Expense NOT saved.",
              f"raise the budget (python3 expenses.py set-budget {category['name']} <amount>) "
              f"or save anyway with --force")
        return OVER_BUDGET
    with conn:
        cur = conn.execute(
            "INSERT INTO expenses (category_id, amount, description, spent_on) VALUES (?, ?, ?, ?)",
            (category["id"], args.amount, args.description, args.today.isoformat()),
        )
    print(f"✓ Expense #{cur.lastrowid} saved: {tl(args.amount)} {category['name']} — {args.description}")
    if status == "over":
        alert(f"'{category['name']}' is now OVER budget for {month} "
              f"({tl(new_total)} / {tl(category['monthly_budget'])}).")
    report_rule(category, status, new_total, month)


def cmd_list(conn, args):
    month = args.month or month_of(args.today)
    rows = conn.execute(
        """SELECT e.id, e.spent_on, c.name AS category, e.amount, e.description
           FROM expenses e JOIN categories c ON c.id = e.category_id
           WHERE substr(e.spent_on, 1, 7) = ?
             AND (? IS NULL OR c.name = ? COLLATE NOCASE)
           ORDER BY e.spent_on, e.id""",
        (month, args.category, args.category),
    ).fetchall()
    if not rows:
        print(f"No expenses for {month}.")
        return
    total = 0
    for r in rows:
        total += r["amount"]
        print(f"#{r['id']:<4} {r['spent_on']}  {r['category']:<14} {tl(r['amount']):>14}  {r['description']}")
    print(f"{'Total':>36} {tl(total):>14}")


def cmd_show(conn, args):
    e = conn.execute("SELECT * FROM expenses WHERE id = ?", (args.expense_id,)).fetchone()
    if not e:
        alert(f"no expense #{args.expense_id}.", "python3 expenses.py list")
        return 1
    c = conn.execute("SELECT * FROM categories WHERE id = ?", (e["category_id"],)).fetchone()
    month = e["spent_on"][:7]
    spent = month_total(conn, c["id"], month)
    print(f"Expense #{e['id']}: {tl(e['amount'])} — {e['description']} ({e['spent_on']})")
    print(f"  └─ category #{c['id']} '{c['name']}': {tl(spent)} spent of "
          f"{tl(c['monthly_budget'])} in {month}")


def cmd_edit(conn, args):
    e = conn.execute("SELECT * FROM expenses WHERE id = ?", (args.expense_id,)).fetchone()
    if not e:
        alert(f"no expense #{args.expense_id}.", "python3 expenses.py list")
        return 1
    category = conn.execute("SELECT * FROM categories WHERE id = ?",
                            (e["category_id"],)).fetchone()
    month = e["spent_on"][:7]
    status, new_total = check_budget(conn, category, args.amount, month, exclude_expense_id=e["id"])
    if status == "over" and not args.force:
        alert(f"changing #{e['id']} to {tl(args.amount)} would put '{category['name']}' "
              f"over budget ({tl(new_total)} / {tl(category['monthly_budget'])}). Not changed.",
              "use a smaller amount or add --force")
        return OVER_BUDGET
    with conn:
        conn.execute("UPDATE expenses SET amount = ? WHERE id = ?", (args.amount, e["id"]))
    print(f"✓ Expense #{e['id']} changed: {tl(e['amount'])} → {tl(args.amount)}")
    report_rule(category, status, new_total, month)


def cmd_delete(conn, args):
    with conn:
        cur = conn.execute("DELETE FROM expenses WHERE id = ?", (args.expense_id,))
    if cur.rowcount == 0:
        alert(f"no expense #{args.expense_id}.", "python3 expenses.py list")
        return 1
    print(f"✓ Expense #{args.expense_id} deleted.")


def build_parser():
    p = argparse.ArgumentParser(description="Expense tracker CLI (SQLite)")
    p.add_argument("--today", type=date.fromisoformat, default=date.today(),
                   help="simulate today's date, YYYY-MM-DD")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("seed", help="add sample categories").set_defaults(func=cmd_seed)

    s = sub.add_parser("add-category", help="create a category with a monthly budget")
    s.add_argument("name"); s.add_argument("budget", type=to_kurus)
    s.set_defaults(func=cmd_add_category)

    s = sub.add_parser("set-budget", help="change a category's monthly budget")
    s.add_argument("name"); s.add_argument("budget", type=to_kurus)
    s.set_defaults(func=cmd_set_budget)

    sub.add_parser("categories", help="budgets and spending this month").set_defaults(func=cmd_categories)

    s = sub.add_parser("add", help="add an expense")
    s.add_argument("amount", type=to_kurus); s.add_argument("category")
    s.add_argument("description")
    s.add_argument("--force", action="store_true", help="save even if over budget")
    s.set_defaults(func=cmd_add)

    s = sub.add_parser("list", help="list expenses of a month")
    s.add_argument("--month", help="YYYY-MM (default: current month)")
    s.add_argument("--category")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("show", help="show an expense and its category")
    s.add_argument("expense_id", type=int); s.set_defaults(func=cmd_show)

    s = sub.add_parser("edit", help="change an expense's amount")
    s.add_argument("expense_id", type=int); s.add_argument("amount", type=to_kurus)
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_edit)

    s = sub.add_parser("delete", help="delete an expense")
    s.add_argument("expense_id", type=int); s.set_defaults(func=cmd_delete)
    return p


MENU = """
========== EXPENSE TRACKER ({month}) ==========
  1) Show budgets
  2) Add expense
  3) List expenses
  4) Show expense details
  5) Edit expense amount
  6) Delete expense
  7) Add category
  8) Change category budget
  0) Exit"""


def ask(prompt, convert=str, default=None):
    while True:
        text = input(f"{prompt}: ").strip()
        if not text and default is not None:
            return default
        try:
            return convert(text)
        except (ValueError, argparse.ArgumentTypeError) as err:
            print(f"   Invalid input ({err}). Try again.")


def yes(prompt):
    return input(f"{prompt} (y/N): ").strip().lower() in ("y", "yes", "e", "evet")


def run_menu(conn, today):
    if not conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]:
        print("No categories yet.")
        if yes("Add sample categories (Food, Transport, Entertainment)?"):
            cmd_seed(conn, None)

    def ns(**kw):
        return argparse.Namespace(today=today, force=False, **kw)

    while True:
        print(MENU.format(month=month_of(today)))
        choice = input("Choose: ").strip()
        print()
        if choice == "0":
            print("Bye! Your data is saved in", DB_PATH.name)
            return
        if choice == "1":
            cmd_categories(conn, ns())
        elif choice == "2":
            cmd_categories(conn, ns())
            a = ns(amount=ask("Amount (TL)", to_kurus),
                   category=ask("Category"),
                   description=ask("Description"))
            if cmd_add(conn, a) == OVER_BUDGET and yes("Save anyway?"):
                a.force = True
                cmd_add(conn, a)
        elif choice == "3":
            cmd_list(conn, ns(month=ask("Month YYYY-MM (Enter = this month)", default=""),
                              category=ask("Category (Enter = all)", default="") or None))
        elif choice == "4":
            cmd_show(conn, ns(expense_id=ask("Expense id", int)))
        elif choice == "5":
            a = ns(expense_id=ask("Expense id", int), amount=ask("New amount (TL)", to_kurus))
            if cmd_edit(conn, a) == OVER_BUDGET and yes("Change anyway?"):
                a.force = True
                cmd_edit(conn, a)
        elif choice == "6":
            eid = ask("Expense id", int)
            if yes(f"Really delete expense #{eid}?"):
                cmd_delete(conn, ns(expense_id=eid))
        elif choice == "7":
            cmd_add_category(conn, ns(name=ask("Category name"),
                                      budget=ask("Monthly budget (TL)", to_kurus)))
        elif choice == "8":
            cmd_set_budget(conn, ns(name=ask("Category name"),
                                    budget=ask("New monthly budget (TL)", to_kurus)))
        else:
            print("Please choose a number from the menu.")
        input("\n(press Enter to continue)")


def main():
    parser = build_parser()
    conn = connect()
    if len(sys.argv) == 1 or sys.argv[1:2] == ["menu"] or (
            len(sys.argv) == 3 and sys.argv[1] == "--today"):
        today = date.fromisoformat(sys.argv[2]) if sys.argv[1:2] == ["--today"] else date.today()
        try:
            run_menu(conn, today)
        except (KeyboardInterrupt, EOFError):
            print("\nBye! Your data is saved in", DB_PATH.name)
        finally:
            conn.close()
        return 0
    args = parser.parse_args()
    try:
        return args.func(conn, args) or 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
