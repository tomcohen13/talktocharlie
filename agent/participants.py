"""Enroll participants in a session, each with an ID that is separate from their nickname."""

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from firebase_admin import db

PARTICIPANT_ID_PATTERN = re.compile(r"user-[0-9a-f]{8}")


class ParticipantIdTaken(Exception):
    """Raised when a newly generated ID already exists in the session."""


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
    Anyone else is enrolled under a new ID.
    """
    if participant_id:
        existing = get_participant(study_id, session_id, participant_id)
        if existing:
            return existing

    while True:
        record = {
            "id": generate_participant_id(),
            "name": name,
            "joinedAt": int(datetime.now(timezone.utc).timestamp()),
        }

        def claim(current):
            if current is not None:
                raise ParticipantIdTaken()
            return record

        try:
            _participant_ref(study_id, session_id, record["id"]).transaction(claim)
            return record
        except ParticipantIdTaken:
            continue
