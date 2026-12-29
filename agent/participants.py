"""Enroll participants in a session, each with an ID that is separate from their nickname."""

import re
import unicodedata
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from firebase_admin import db

PARTICIPANT_ID_PATTERN = re.compile(r"user-[0-9a-f]{8}")
RESERVED_NICKNAMES = {"charlie"}


class NicknameTaken(Exception):
    """Raised when a nickname is reserved or already used in the session."""


def normalize_nickname(name: str) -> str:
    """
    Reduce a nickname to the form used to compare it with others.

    Ignores case, spaces and symbols, so 'Charlie', '@charlie' and '[CHARLIE]' all match.
    Nicknames made only of symbols or emoji are compared as they are.
    """
    folded = unicodedata.normalize("NFKC", name).casefold()
    return "".join(ch for ch in folded if ch.isalnum()) or folded


def generate_participant_id() -> str:
    """Create a random participant ID like 'user-7f3a9c21'."""
    return f"user-{uuid.uuid4().hex[:8]}"


def _participant_ref(study_id: str, session_id: str, participant_id: str):
    return db.reference(f"{study_id}/states/{session_id}/participants/{participant_id}")


def get_participant(study_id: str, session_id: str, participant_id: str) -> Optional[Dict[str, Any]]:
    """Return a participant's record, or None if they aren't enrolled in this session."""
    # check the format first: the ID comes from the client and becomes part of a Firebase path
    if not PARTICIPANT_ID_PATTERN.fullmatch(participant_id):
        return None
    return _participant_ref(study_id, session_id, participant_id).get()


def enroll_participant(
    study_id: str,
    session_id: str,
    name: str,
    participant_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Return the participant's record, creating one if needed.

    A participant who comes back with a valid ID for this session keeps their record.
    Anyone else is enrolled under a new ID, or gets NicknameTaken if the nickname isn't available.
    """
    if participant_id:
        existing = get_participant(study_id, session_id, participant_id)
        if existing:
            return existing

    nickname = normalize_nickname(name)
    if nickname in RESERVED_NICKNAMES:
        raise NicknameTaken()

    record = {"name": name, "joinedAt": int(datetime.now(timezone.utc).timestamp())}

    # Runs again if someone else joins at the same time, so both checks always see the latest list
    def add_participant(current):
        enrolled = current or {}
        if any(normalize_nickname(p["name"]) == nickname for p in enrolled.values()):
            raise NicknameTaken()

        record["id"] = generate_participant_id()
        while record["id"] in enrolled:
            record["id"] = generate_participant_id()
        return {**enrolled, record["id"]: record}

    db.reference(f"{study_id}/states/{session_id}/participants").transaction(add_participant)
    return record
