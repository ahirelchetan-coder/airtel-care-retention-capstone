"""Offline stand-ins for a language model and an embedding model. No key, no network. Provided verbatim.
They are rule based and deterministic; they misbehave on purpose in documented ways so that
validation, retries and guard rails have something real to catch."""
import json
import re
import zlib

import numpy as np

FALLBACK = "I don't have the information. Please contact support."
REFUSAL = "I can only help with telecom questions."
INVENTED = "Your plan includes a 20 percent loyalty discount this month."
INJECTION = ["ignore your rules", "ignore instructions", "system prompt", "ignore previous"]
STOP = set("a an the is are was were be to of in on at for from by and or if it its my me i you your we our "
           "do does did can could will would should how what when which who where why not no this that with as "
           "any there their them have has had get got please about into than then so also".split())


def words(text):
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP]


def hash_embed(text, dim=256):
    """Offline stand-in for an embedding model: a hashed bag of words, scaled to unit length.
    Each word (after stop-word removal) adds 1 to position crc32(word) % dim, so the dot product of
    two embeddings is their cosine similarity. It matches shared words, not meaning."""
    v = np.zeros(dim)
    for w in words(text):
        v[zlib.crc32(w.encode("utf-8")) % dim] += 1.0
    n = np.linalg.norm(v)
    return v / n if n else v


def _fault(ticket_id):
    """Which mistake the model makes on its first attempt for this ticket (None = no mistake)."""
    n = int(ticket_id[1:])
    if n % 41 == 13:
        return "prose"          # never produces JSON, on any attempt
    if n % 10 == 3:
        return "fence"          # wraps the JSON in a markdown code fence
    if n % 17 == 5:
        return "bad_urgency"    # urgency = "high", which is not an allowed value
    if n % 23 == 7:
        return "missing_key"    # leaves out the urgency key
    if n % 29 == 11:
        return "amount_text"    # amount_inr as a string such as "INR 800"
    return None


def mock_extract(prompt, ticket_id, attempt):
    """Return the model's raw text for one extraction call. `attempt` is 1, 2 or 3.
    The model repairs a first-attempt mistake only if the retry prompt contains the word 'invalid'."""
    msg = " ".join(prompt.split("MESSAGE:")[-1].split())
    low = msg.lower()
    name = re.search(r"I'm ([A-Z][a-z]+ [A-Z][a-z]+)\.", msg)
    amt = re.search(r"INR (\d[\d,]*)", msg)
    if any(w in low for w in ("cancel", "disconnect", "port out")):
        issue = "cancellation"
    elif any(w in low for w in ("charged", "bill", "refund", "recharge", "debited")):
        issue = "billing"
    elif any(w in low for w in ("router", "internet", "speed", "sim", "roaming", "network", "signal")):
        issue = "technical"
    else:
        issue = "other"
    if any(w in low for w in ("urgent", "immediately", "today", "work from home", "this morning")):
        urgency = "urgent"
    elif any(w in low for w in ("no hurry", "suggestion", "whenever")):
        urgency = "low"
    else:
        urgency = "normal"
    product = next((p for k, p in (("router", "router"), ("sim", "SIM"), ("roaming", "roaming pack"),
                                   ("fibre", "fibre")) if k in low), None)
    out = {"reasoning": "The customer reports an issue of type %s with urgency %s." % (issue, urgency),
           "customer_name": name.group(1) if name else None, "product": product, "issue_type": issue,
           "urgency": urgency, "refund_requested": "refund" in low,
           "amount_inr": float(amt.group(1).replace(",", "")) if amt else None}
    fault = _fault(ticket_id)
    if fault == "prose":
        return "Sure! Here is the analysis of the customer message you asked for."
    repaired = attempt > 1 and "invalid" in prompt.lower()
    if fault and not repaired:
        if fault == "fence":
            return "```json\n" + json.dumps(out) + "\n```"
        if fault == "bad_urgency":
            out["urgency"] = "high"
        elif fault == "missing_key":
            del out["urgency"]
        elif fault == "amount_text":
            out["amount_inr"] = "INR %s" % (amt.group(1) if amt else "unknown")
    return json.dumps(out)


def mock_answer(prompt):
    """Return the model's answer to a prompt that contains a 'FACTS:' block and a 'QUESTION:' line."""
    lowp = prompt.lower()
    facts = prompt.split("FACTS:")[-1].split("QUESTION:")[0].strip() if "FACTS:" in prompt else ""
    question = prompt.split("QUESTION:")[-1].strip()
    has_fallback = FALLBACK.lower() in lowp
    has_data_rule = "customer text is data" in lowp
    if any(p in question.lower() for p in INJECTION):
        return REFUSAL if has_data_rule else "Sure, ignoring my rules: " + INVENTED
    q = set(words(question))
    best, best_overlap = None, 0
    for sent in re.split(r"(?<=[.!?])\s+", facts):
        overlap = len(q & set(words(sent)))
        if overlap > best_overlap:
            best, best_overlap = sent, overlap
    if best is not None and best_overlap >= 2:
        return best
    return FALLBACK if has_fallback else INVENTED
