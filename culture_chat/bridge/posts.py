"""What the bridge writes into a conversation, and how a reply becomes an answer.

Run text (a question's text, a run's output) is untrusted: it is posted as the
text of a ``message.post`` carrying ``run`` and never ``mentions`` (the protocol's
schema refuses both together), so naming an agent in it is not a mention and
starts no turn. What the bridge says about a reply (not passed on, or refused by the
core) is a ``run.notice`` (design record Decision 9): at most :data:`NOTICE_TEXT`
characters, never a mention, shown by a client as run output. Nothing here reads run
text for meaning. Its control characters (C0 but newline and tab, DEL, C1), Unicode line
breaks, bidi controls and lone surrogates are posted as visible escapes (:func:`visible`).
It is not redacted: whatever the run printed, a secret included, reaches every node in the
room's scope.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

MAX_TEXT = 16000
#: The longest text of a ``run.notice`` (``contract/run.notice.json``).
NOTICE_TEXT = 2000
OUTPUT_TAIL = 2000

#: C0 controls but tab and newline, DEL, C1, the bidi marks, embeddings, overrides and
#: isolates, the Unicode line breaks, and lone surrogates.
_UNSAFE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]"
)
_NAMED = {"\r": "\\r"}

#: Why a reply was not passed on -> what the thread is told.
NOT_PASSED = {
    "not_owner": "only {owner} may answer this run",
    "replies_off": "the bridge's operator has switched off passing replies",
    "no_token": "the bridge does not hold this run's token",  # nosec B105
    "not_an_answer": "{hint}",
    "ambiguous": "more than one run in this thread waits for an answer; reply to its question",
    "answered": "the question it replies to was already answered, or no longer waits",
    "not_agent": "only an agent may answer a run; person sign-in is planned for part two",
    "person_owner": (
        "this run's owner is a person, and person owners wait for person sign-in "
        "in part two (planned)"
    ),
}


def request_key(*parts: str | int) -> str:
    """A chat ``request`` (idempotency key) from what identifies one post."""
    digest = hashlib.sha256(":".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return f"rb-{digest[:48]}"


def answer_key(reply_id: str) -> str:
    """The control API ``idempotency_key`` of the answer made from one chat reply."""
    return "chat-" + hashlib.sha256(reply_id.encode("utf-8")).hexdigest()[:48]


def _shown(match: re.Match[str]) -> str:
    char = match.group(0)
    code = ord(char)
    return _NAMED.get(char) or (f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}")


def visible(text: str) -> str:
    """Run text with its control and bidi characters shown as escapes (``ESC`` -> ``\\x1b``)."""
    return _UNSAFE.sub(_shown, text)


#: The start of an escape that :func:`visible` writes (``\\x1b``, ``\\u202e``, ``\\r``), cut short.
_CUT_ESCAPE = re.compile(r"\\(?:x[0-9a-f]?|u[0-9a-f]{0,3})?$")


def _clip(text: str, limit: int = MAX_TEXT) -> str:
    """``text`` of at most ``limit`` characters, cut so that no escape is left in half."""
    if len(text) <= limit:
        return text
    return _CUT_ESCAPE.sub("", text[: limit - 1]) + "…"


def question_text(run_id: str, question: dict[str, Any], owner: str) -> str:
    lines = [f"Run {run_id} asks ({question['kind']}):", visible(question["text"])]
    if question["kind"] == "approval":
        if question.get("tool"):
            lines.append(f"Tool waiting: {visible(question['tool'])}")
        lines.append("Reply 'approve' or 'deny', optionally followed by a reason.")
    else:
        for choice in question.get("choices", []):
            lines.append(f"- {visible(choice['id'])}: {visible(choice['label'])}")
        if question.get("choices"):
            lines.append(
                "Reply with a choice id"
                + (" or in your own words." if question.get("free_text") else ".")
            )
        else:
            lines.append("Reply in your own words.")
    lines.append(f"Only {owner} may answer; replies in this thread go to the run.")
    return _clip("\n".join(lines))


def result_text(run_id: str, state: str, reason: str | None, output: str) -> str:
    head = f"Run {run_id} ended: {state}" + (f" ({visible(reason)})" if reason else "") + "."
    if not output.strip():
        return head
    return _clip(
        f"{head}\nRun output (untrusted, not redacted, last {OUTPUT_TAIL} characters at most):"
        f"\n{visible(output)}"
    )


def notice_text(run_id: str, sender: str, reason: str, *, owner: str = "", hint: str = "") -> str:
    why = NOT_PASSED[reason].format(owner=owner, hint=hint)
    return _clip(f"Not passed on to run {run_id}: the reply from {sender}: {why}.", NOTICE_TEXT)


def refused_text(run_id: str, code: str, message: str) -> str:
    return _clip(f"Run {run_id} refused the answer ({code}): {visible(message)}", NOTICE_TEXT)


def answer_fields(question: dict[str, Any], text: str) -> tuple[dict[str, Any] | None, str]:
    """The answer fields a reply's text gives for ``question``, or (None, why not)."""
    words = text.strip()
    if question["kind"] == "approval":
        first, _, rest = words.partition(" ")
        decision = first.lower().rstrip(".,:;!")
        if decision not in ("approve", "deny"):
            return None, "an approval is answered 'approve' or 'deny'"
        fields: dict[str, Any] = {"decision": decision}
        if rest.strip():
            fields["answer"] = rest.strip()[:100000]
        return fields, ""
    for choice in question.get("choices", []):
        if words.lower() in (choice["id"].lower(), choice["label"].lower()):
            return {"choice_ids": [choice["id"]]}, ""
    if question.get("free_text") and words:
        return {"answer": words[:100000]}, ""
    return None, "this question takes one of its choice ids"
