from xiaozhi.database.sqlite_store import SQLiteStore


def test_community_chat_owner_and_unread_state(tmp_path):
    store = SQLiteStore(str(tmp_path / "community.db"))
    alice = store.create_user("community_alice", "Password123!")
    bob = store.create_user("community_bob", "Password123!")

    message = store.add_community_chat(alice["id"], alice["username"], "user", "Halo Bob")
    assert store.get_community_chat(message["id"])["content"] == "Halo Bob"
    assert [row["id"] for row in store.list_community_chats()] == [message["id"]]
    assert store.get_unread_chat_count(bob["id"]) == 1
    assert store.delete_community_chat(message["id"], bob["id"]) is False

    store.mark_chat_read(bob["id"])
    assert store.get_unread_chat_count(bob["id"]) == 0
    assert store.delete_community_chat(message["id"], alice["id"]) is True
