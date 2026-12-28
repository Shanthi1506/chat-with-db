"""Chat with a Database: plain English -> SQL (local Ollama model) -> answer."""
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request

MODEL = os.environ.get("MODEL", "qwen2.5-coder:3b")
OLLAMA_URL = "http://localhost:11434/api/chat"
DB_FILE = "shop.db"
LOG_FILE = "answers.txt"
MAX_ROWS = 50

SYSTEM_PROMPT = """You turn questions about a shop into SQLite queries.

Tables:
customers(customer_id, name, city, joined_on)
products(product_id, name, category, price)
orders(order_id, customer_id, order_date, status)  -- status: delivered, shipped, cancelled
order_items(order_id, product_id, quantity, unit_price)

Rules:
- Reply with JSON only: {"type": "sql" | "clarify" | "no_data", "sql": "...", "message": "..."}
- "sql": one SELECT query. Give every result column a clear alias.
- "clarify": the question can be read in more than one way. Put your question in "message".
- "no_data": the tables do not hold the information. Explain in "message".
- Sales, revenue, spending and units sold: use quantity * unit_price and exclude status = 'cancelled'.
- Counting orders: include every status unless the user names one.
- Dates are text in YYYY-MM-DD format.
- A follow-up such as "And for Coimbatore?" means: repeat the previous query with that change.

Example:
Question: How many orders came from Chennai?
{"type":"sql","sql":"SELECT COUNT(*) AS chennai_orders FROM orders o JOIN customers c ON c.customer_id = o.customer_id WHERE c.city = 'Chennai'","message":""}
Question: And for Coimbatore?
{"type":"sql","sql":"SELECT COUNT(*) AS coimbatore_orders FROM orders o JOIN customers c ON c.customer_id = o.customer_id WHERE c.city = 'Coimbatore'","message":""}
"""

MISSING = r"\b(profits?|margins?|stock|inventory|e-?mails?|phones?|address|ratings?|reviews?|suppliers?|discounts?|payments?|age|gender)\b"
WRITE_REQUEST = r"^\s*(please\s+)?(delete|drop|update|insert|remove|change|add|alter|truncate)\b"
MEASURE = r"\b(revenue|sales|money|amount|value|spend\w*|spent|quantity|units|sold|orders?|count|price[ds]?|expensive)\b"


def connect():
    """Open the database so that it can only be read."""
    if not os.path.exists(DB_FILE):
        sys.exit(f"{DB_FILE} not found. Create it first (see README.md).")
    return sqlite3.connect(f"file:{DB_FILE}?mode=ro", uri=True)


def allow_reads_only(action, *_):
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ,
               sqlite3.SQLITE_FUNCTION, 33}  # 33 = recursive query
    return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY


def run_query(sql):
    if not re.match(r"\s*(select|with)\b", sql, re.I):
        raise PermissionError("Only SELECT queries are allowed.")
    db = connect()
    db.set_authorizer(allow_reads_only)
    start = time.time()
    db.set_progress_handler(lambda: time.time() - start > 5, 10000)
    try:
        cursor = db.execute(sql)  # execute() refuses more than one statement
        columns = [d[0] for d in cursor.description]
        return columns, cursor.fetchmany(MAX_ROWS + 1)
    finally:
        db.close()


def check_question(question):
    """Simple checks done in code, so they do not depend on the model."""
    q = question.lower()
    if re.search(WRITE_REQUEST, q):
        return "I can only read data. I cannot change or delete anything."
    if re.search(MISSING, q):
        return "The database does not have that information."
    if re.search(r"\b(best|top)\b", q) and not re.search(MEASURE, q):
        return "Best by what: money (revenue), units sold, or number of orders?"
    db = connect()
    shared = db.execute("SELECT name, GROUP_CONCAT(city, '|') FROM customers "
                        "GROUP BY name HAVING COUNT(*) > 1").fetchall()
    db.close()
    for name, cities in shared:
        cities = cities.split("|")
        if re.search(rf"\b{name.lower()}\b", q) and not any(c.lower() in q for c in cities):
            return f"There is more than one {name}. Which one: {' or '.join(cities)}?"
    return None


def ask_model(messages):
    body = json.dumps({"model": MODEL, "messages": messages, "stream": False,
                       "format": "json", "options": {"temperature": 0}}).encode()
    request = urllib.request.Request(OLLAMA_URL, body, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return json.load(response)["message"]["content"]
    except urllib.error.URLError as error:
        sys.exit(f"Cannot use Ollama ({error}). Is it running, and is {MODEL} downloaded?")


def make_table(columns, rows):
    cells = [columns] + [["" if v is None else str(v) for v in r] for r in rows]
    widths = [max(len(row[i]) for row in cells) for i in range(len(columns))]
    lines = [" | ".join(v.ljust(w) for v, w in zip(row, widths)) for row in cells]
    lines.insert(1, "-+-".join("-" * w for w in widths))
    return "\n".join(lines)


def describe(columns, rows):
    if not rows or all(v is None for v in rows[0]):
        return "No matching records were found."
    first = ", ".join(f"{c.replace('_', ' ')} = {v}" for c, v in zip(columns, rows[0]))
    if len(rows) == 1:
        return first
    count = f"more than {MAX_ROWS}" if len(rows) > MAX_ROWS else str(len(rows))
    return f"Found {count} rows. First row: {first}"


def answer(question, history):
    reply = check_question(question)
    if reply:
        history += [{"role": "user", "content": question},
                    {"role": "assistant", "content": json.dumps({"type": "clarify", "message": reply})}]
        return reply

    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + history[-8:]
    messages.append({"role": "user", "content": question})
    for attempt in range(2):
        raw = ask_model(messages)
        try:
            result = json.loads(raw)
            kind = result.get("type")
            if kind in ("clarify", "no_data"):
                output = result.get("message") or (
                    "Could you explain what you mean?" if kind == "clarify"
                    else "The database does not have that information.")
            else:
                sql = result["sql"].strip()
                columns, rows = run_query(sql)
                output = (f"Answer: {describe(columns, rows)}\n\n"
                          f"{make_table(columns, rows[:MAX_ROWS])}\n\nSQL: {sql}")
                if "cancelled" in sql.lower():
                    output += "\nNote: the query filters on order status 'cancelled'."
            history += [{"role": "user", "content": question},
                        {"role": "assistant", "content": raw}]
            return output
        except PermissionError as error:
            return f"Blocked: {error}"
        except (ValueError, KeyError, TypeError, AttributeError, sqlite3.Error, sqlite3.Warning) as error:
            messages += [{"role": "assistant", "content": raw},
                         {"role": "user", "content": f"That failed: {error}. Reply again with corrected JSON."}]
    return "Sorry, I could not answer that. Please ask it in a different way."


def main():
    connect().close()
    history = []
    print(f"Chat with the shop database (model: {MODEL}). Type 'exit' to quit, 'reset' to start over.")
    while True:
        try:
            question = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if question.lower() in ("exit", "quit"):
            break
        if question.lower() == "reset":
            history.clear()
            print("Conversation cleared.")
            continue
        if question:
            output = answer(question, history)
            print("\n" + output)
            with open(LOG_FILE, "a", encoding="utf-8") as log:
                log.write(f"Q: {question}\n{output}\n\n")


if __name__ == "__main__":
    main()
