"""Tests for participant and message IDs. Firebase is replaced with an in-memory fake."""

import re

import pytest
from fastapi.testclient import TestClient
from firebase_admin import db

from agent import participants
from agent.participants import enroll_participant, get_participant
from agent.utils import create_raw_message

STUDY = "test-study"


class FakeRef:
    def __init__(self, store, path):
        # same rule as the real SDK
        if any(ch in path for ch in "[].?#$"):
            raise ValueError(f"Invalid path: {path}")
        self.store, self.path = store, path

    def get(self):
        return self.store.get(self.path)

    def set(self, value):
        self.store[self.path] = value

    def transaction(self, update):
        self.store[self.path] = update(self.store.get(self.path))
        return self.store[self.path]


@pytest.fixture
def store(monkeypatch):
    data = {}
    monkeypatch.setattr(db, "reference", lambda path: FakeRef(data, path))
    return data


def test_same_nickname_gets_different_ids(store):
    first = enroll_participant(STUDY, "s1", "Maya")
    second = enroll_participant(STUDY, "s1", "Maya")

    assert re.fullmatch(r"user-[0-9a-f]{8}", first["id"])
    assert first["id"] != second["id"]


def test_returning_participant_keeps_their_record(store):
    first = enroll_participant(STUDY, "s1", "Maya")

    assert enroll_participant(STUDY, "s1", "Maya", first["id"]) == first
    assert len(store) == 1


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
    ids = [create_raw_message("hi", "user", "user-7f3a9c21")["id"] for _ in range(20)]

    assert all(re.fullmatch(r"msg-\d{13}-[0-9a-f]{4}", i) for i in ids)
    assert min(ids) > "1767000000000-Maya"


@pytest.fixture
def client(store, monkeypatch):
    import app

    monkeypatch.setenv("STUDY_ID", STUDY)
    # not used as a context manager, so startup (Redis, Firebase, LLMs) doesn't run
    return TestClient(app.app)


@pytest.mark.parametrize("name", ["Maya", "J.R.", "a/b", "#$?[]", "Lee 🤠", "Al", "x" * 50])
def test_join_returns_an_id_for_any_nickname(client, store, name):
    response = client.post("/chat/join", json={"name": name, "session_id": "s1"})

    assert response.status_code == 201
    body = response.json()
    assert body["name"] == name
    assert get_participant(STUDY, "s1", body["participant_id"])["name"] == name

    [join] = [m for path, m in store.items() if "/chat/messages/" in path]
    assert (join["type"], join["content"], join["senderId"]) == ("join", name, body["participant_id"])


@pytest.mark.parametrize("name", ["", "    ", "M", " M ", "x" * 51])
def test_join_rejects_nicknames_that_are_too_short_or_long(client, store, name):
    assert client.post("/chat/join", json={"name": name, "session_id": "s1"}).status_code == 422
    assert store == {}
