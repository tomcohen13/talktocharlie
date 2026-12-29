"""Tests for participants, nicknames and message IDs. Firebase is replaced with an in-memory fake."""

import copy
import re

import pytest
from fastapi.testclient import TestClient
from firebase_admin import db

from agent import participants
from agent.participants import NicknameTaken, enroll_participant, get_participant
from agent.utils import create_raw_message

STUDY = "test-study"


class FakeRef:
    """A path in a nested dict, with the parts of the Firebase API we use."""

    def __init__(self, store, path):
        # same rule as the real SDK
        if any(ch in path for ch in "[].?#$"):
            raise ValueError(f"Invalid path: {path}")
        self.store, self.keys = store, path.split("/")

    def get(self):
        node = self.store
        for key in self.keys:
            node = (node or {}).get(key)
        return copy.deepcopy(node)

    def set(self, value):
        node = self.store
        for key in self.keys[:-1]:
            node = node.setdefault(key, {})
        node[self.keys[-1]] = copy.deepcopy(value)

    def transaction(self, update):
        self.set(update(self.get()))
        return self.get()


@pytest.fixture
def store(monkeypatch):
    data = {}
    monkeypatch.setattr(db, "reference", lambda path: FakeRef(data, path))
    return data


@pytest.fixture
def client(store, monkeypatch):
    import app

    monkeypatch.setenv("STUDY_ID", STUDY)
    # not used as a context manager, so startup (Redis, Firebase, LLMs) doesn't run
    return TestClient(app.app)


@pytest.fixture
def charlie_calls(monkeypatch):
    """Record what would be sent to Charlie, without calling the model."""
    import app

    calls = []

    async def fake_process(content, session_id):
        calls.append((content, session_id))

    monkeypatch.setattr(app, "_process_and_maybe_intervene", fake_process)
    return calls


def join(client, name, session="s1", **extra):
    return client.post("/chat/join", json={"name": name, "session_id": session, **extra})


def saved_messages(type, session="s1"):
    messages = db.reference(f"{STUDY}/states/{session}/chat/messages").get() or {}
    return [m for m in messages.values() if m["type"] == type]


# --- IDs ---

def test_participants_get_different_random_ids(store):
    maya = enroll_participant(STUDY, "s1", "Maya")
    sam = enroll_participant(STUDY, "s1", "Sam")

    assert re.fullmatch(r"user-[0-9a-f]{8}", maya["id"])
    assert maya["id"] != sam["id"]
    assert get_participant(STUDY, "s1", maya["id"]) == maya
    assert get_participant(STUDY, "s1", sam["id"]) == sam


def test_returning_participant_keeps_their_record(store):
    maya = enroll_participant(STUDY, "s1", "Maya")
    before = copy.deepcopy(store)

    assert enroll_participant(STUDY, "s1", "Maya", maya["id"]) == maya
    assert store == before


def test_id_from_another_session_is_not_accepted(store):
    other = enroll_participant(STUDY, "s1", "Maya")

    assert get_participant(STUDY, "s2", other["id"]) is None
    assert enroll_participant(STUDY, "s2", "Maya", other["id"])["id"] != other["id"]


@pytest.mark.parametrize("bad_id", ["Maya", "J.R.", "__mediator__", "user-7f3a9c21/name", "user-7f3a9c21\n", ""])
def test_malformed_id_is_not_looked_up(store, bad_id):
    assert get_participant(STUDY, "s1", bad_id) is None


def test_taken_id_is_replaced_with_a_new_one(store, monkeypatch):
    ids = iter(["user-aaaaaaaa", "user-aaaaaaaa", "user-bbbbbbbb"])
    monkeypatch.setattr(participants, "generate_participant_id", lambda: next(ids))

    maya = enroll_participant(STUDY, "s1", "Maya")
    sam = enroll_participant(STUDY, "s1", "Sam")

    assert (maya["id"], sam["id"]) == ("user-aaaaaaaa", "user-bbbbbbbb")
    assert get_participant(STUDY, "s1", maya["id"])["name"] == "Maya"


def test_message_ids_are_unique_and_sort_after_old_ones():
    ids = [create_raw_message("hi", "user", "user-7f3a9c21", "Maya")["id"] for _ in range(20)]

    assert all(re.fullmatch(r"msg-\d{13}-[0-9a-f]{4}", i) for i in ids)
    assert min(ids) > "1767000000000-Maya"


# --- Nicknames ---

@pytest.mark.parametrize("name", ["Maya", "maya", "MAYA!", "@maya", "m a y a"])
def test_nickname_can_only_be_used_once_per_session(client, store, name):
    join(client, "Maya")
    before = copy.deepcopy(store)

    assert join(client, name).status_code == 409
    assert store == before
    assert join(client, name, session="s2").status_code == 201


@pytest.mark.parametrize("name", ["charlie", "Charlie", "@charlie", "[CHARLIE]", "c h a r l i e", "ｃｈａｒｌｉｅ"])
def test_charlie_is_reserved(client, store, name):
    assert join(client, name).status_code == 409
    assert store == {}


@pytest.mark.parametrize("name", ["Charlie B", "Charlie2", "Charlotte"])
def test_names_similar_to_charlie_are_allowed(client, name):
    assert join(client, name).status_code == 201


def test_emoji_nicknames_are_compared_as_they_are(store):
    enroll_participant(STUDY, "s1", "🤠🤠")
    enroll_participant(STUDY, "s1", "🎉🎉")

    with pytest.raises(NicknameTaken):
        enroll_participant(STUDY, "s1", "🤠🤠")


def test_nickname_taken_during_a_simultaneous_join_is_rejected(store, monkeypatch):
    real_transaction = FakeRef.transaction

    def transaction_with_rival(self, update):
        # someone else enrolls first, so Firebase runs our update again on the new data
        update(self.get())
        self.set({"user-aaaaaaaa": {"id": "user-aaaaaaaa", "name": "Maya", "joinedAt": 0}})
        return real_transaction(self, update)

    monkeypatch.setattr(FakeRef, "transaction", transaction_with_rival)
    with pytest.raises(NicknameTaken):
        enroll_participant(STUDY, "s1", "Maya")


# --- Endpoints ---

@pytest.mark.parametrize("name", ["Maya", "J.R.", "a/b", "#$?[]", "Lee 🤠", "Al", "x" * 50])
def test_join_returns_an_id_for_any_nickname(client, name):
    response = join(client, name)

    assert response.status_code == 201
    body = response.json()
    assert body["name"] == name
    assert get_participant(STUDY, "s1", body["participant_id"])["name"] == name

    [message] = saved_messages("join")
    assert (message["content"], message["senderId"], message["senderName"]) == (name, body["participant_id"], name)


@pytest.mark.parametrize("name", ["", "    ", "M", " M ", "x" * 51])
def test_join_rejects_nicknames_that_are_too_short_or_long(client, store, name):
    assert join(client, name).status_code == 422
    assert store == {}


def test_rejoining_with_a_saved_id_keeps_id_and_nickname(client):
    first = join(client, "Maya").json()
    again = join(client, "Maya", participant_id=first["participant_id"])

    assert again.status_code == 201
    assert again.json() == first


def test_message_is_saved_with_sender_id_and_name(client, charlie_calls):
    maya = join(client, "Maya").json()
    response = client.post(
        "/chat/message",
        json={"participant_id": maya["participant_id"], "content": "hi all", "session_id": "s1"},
    )

    assert response.status_code == 201
    [message] = saved_messages("user")
    assert (message["content"], message["senderId"], message["senderName"]) == (
        "hi all", maya["participant_id"], "Maya",
    )
    assert message["id"] == response.json()["message_id"]
    assert charlie_calls == [("hi all", "s1")]


def test_leave_is_saved_with_sender_id_and_name(client):
    maya = join(client, "Maya").json()
    response = client.post("/chat/leave", json={"participant_id": maya["participant_id"], "session_id": "s1"})

    assert response.status_code == 200
    [leave] = saved_messages("leave")
    assert (leave["content"], leave["senderId"], leave["senderName"]) == ("Maya", maya["participant_id"], "Maya")


@pytest.mark.parametrize("path", ["/chat/message", "/chat/leave"])
@pytest.mark.parametrize("sender", ["Maya", "__mediator__", "user-00000000", "from another session"])
def test_unknown_sender_is_rejected(client, store, charlie_calls, path, sender):
    if sender == "from another session":
        sender = join(client, "Maya", session="s2").json()["participant_id"]
    before = copy.deepcopy(store)

    response = client.post(path, json={"participant_id": sender, "content": "hi", "session_id": "s1"})

    assert response.status_code == 404
    assert store == before
    assert charlie_calls == []
