"""Local intent classification, allowlisted tools and evidence-only responses."""
import math
import re
from collections import Counter

from .security import require
from .tracking import lookup, view

# A tiny multinomial naive Bayes model selects a tool. It never generates facts.
EXAMPLES = {
    "track_order": [
        "where is my order", "where is my food now", "track my order please",
        "when will my delivery arrive", "what is the status", "show rider location",
        "how long until my food arrives", "eta please", "where is the driver",
        "what time will my order be here", "check delivery progress",
    ],
    "explain_delay": [
        "why is it late", "why is my order late", "what is causing the delay",
        "why is my food delayed", "why is my order taking so long",
        "still waiting for my delivery", "why has it not arrived yet",
        "why is it stuck", "where is the holdup", "what went wrong",
        "my order is overdue", "why so slow",
    ],
}


def tokens(text):
    return re.findall("[a-z]+", text.lower())


COUNTS = {tool: Counter(word for line in lines for word in tokens(line))
          for tool, lines in EXAMPLES.items()}
VOCAB = set().union(*COUNTS.values())


def choose_tool(text):
    words = set(tokens(text)) & VOCAB
    require(words - {"is", "my", "the", "it", "a", "please", "what", "for", "be"},
            422, "unknown_question", "Ask about order location, status or delay")

    def score(name):
        counts = COUNTS[name]
        denominator = sum(counts.values()) + len(VOCAB)
        return sum(math.log((counts[w] + 1) / denominator) for w in words)

    return max(COUNTS, key=score)


def reason(row):
    status = row["status"]
    if status in ("CANCELLED", "DELIVERED"):
        return "CLOSED", "This order is closed."
    if not row["paid"]:
        return "AWAITING_PAYMENT", "Payment has not been confirmed."
    if status == "PLACED":
        return "AWAITING_RESTAURANT", "The restaurant has not accepted yet."
    if status == "ACCEPTED":
        return "PREPARATION", "The restaurant has not marked the food ready."
    if not row["rider_id"]:
        return "AWAITING_RIDER", "No rider has accepted this delivery yet."
    if row["seen_at"] is None:
        return "STALE_LOCATION", "There is no current rider location."
    if status == "READY":
        return "AWAITING_PICKUP", "The rider has not confirmed pickup."
    return "IN_TRANSIT", "The rider has picked up the order."


def track_order(conn, oid, user):
    row = lookup(conn, oid, user, customer_only=True)
    state = view(row)
    answer = {
        "PLACED": "Your order has been placed.",
        "ACCEPTED": "The restaurant is preparing your order.",
        "READY": "Your order is ready for pickup.",
        "PICKED_UP": "Your rider has picked up your order and is on the way.",
        "DELIVERED": "Your order was delivered.",
        "CANCELLED": "Your order was cancelled.",
    }[row["status"]]
    if state["rider_location"] and row["status"] == "PICKED_UP":
        answer += f" Your rider is about {row['remaining']/1000:.1f} km away."
    if state["eta_seconds"]:
        minutes = math.ceil(state["eta_seconds"] / 60)
        answer += f" Estimated arrival in {minutes} minute{'s' if minutes != 1 else ''}."
    elif state["eta_seconds"] is None and row["status"] != "CANCELLED":
        answer += " No current ETA is available."
    return {"order": state, "answer": answer}


def explain_delay(conn, oid, user):
    row = lookup(conn, oid, user, customer_only=True)
    code, detail = reason(row)
    return {"order": view(row), "delay_reason": code,
            "answer": f"Your order is {row['status']}. {detail} "
                      "There is no confirmed cause of delay on record."}


TOOLS = {"track_order": track_order, "explain_delay": explain_delay}


def ask(conn, user, body, limit):
    user.check("customer")
    name = choose_tool(body.question)
    allowed = conn.execute("""
        INSERT INTO rate_buckets AS b(actor_id,minute,calls)
        VALUES (%s,date_trunc('minute',statement_timestamp()),1)
        ON CONFLICT(actor_id) DO UPDATE SET minute=excluded.minute,
            calls=CASE WHEN b.minute=excluded.minute THEN b.calls+1 ELSE 1 END
        WHERE b.minute<>excluded.minute OR b.calls<%s RETURNING calls
    """, (user.id, limit)).fetchone()
    require(allowed, 429, "rate_limited", "Support limit reached, retry next minute")
    # The identity and ID come from the authenticated request, never from free text.
    result = TOOLS[name](conn, body.order_id, user)
    return {"tool": name, **result}
