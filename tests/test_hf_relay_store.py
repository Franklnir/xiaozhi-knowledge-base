from xiaozhi.database.store import HFJsonStore


def test_hf_relay_room_roundtrip_after_module_split(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_DB_LOCAL_ONLY", "1")
    monkeypatch.setenv("HF_DB_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGINGFACEHUB_API_TOKEN", raising=False)

    store = HFJsonStore()
    user = store.create_user("relay_local_test", "pw12345678")
    room = store.save_real_relay_room(
        user["id"],
        nama_tempat="Ruang Tes",
        jumlah_relay=1,
        relays=[{
            "nama_relay": "Lampu Tes",
            "voice_command_on": "nyalakan lampu tes",
            "voice_command_off": "matikan lampu tes",
        }],
        api_slug="ruang-tes",
        api_token="token-test-12345678",
        api_client_id="device-test",
    )

    reopened = HFJsonStore()
    rooms = reopened.list_real_relay_rooms(user["id"])
    assert len(rooms) == 1
    assert rooms[0]["id"] == room["id"]
    assert rooms[0]["relays"][0]["nama_relay"] == "Lampu Tes"


def test_hf_account_material_and_device_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_DB_LOCAL_ONLY", "1")
    monkeypatch.setenv("HF_DB_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGINGFACEHUB_API_TOKEN", raising=False)

    store = HFJsonStore()
    user = store.create_user("store_domains_test", "pw12345678")
    material_id = store.add_material(
        user["id"], "Materi Tes", "Umum", "Isi materi untuk pengujian roundtrip.", "tes"
    )
    device = store.register_device(
        user["id"], mac_address="AA:BB:CC:DD:EE:01", name="Board Tes"
    )

    reopened = HFJsonStore()
    assert reopened.get_user(user["id"])["username"] == "store_domains_test"
    assert reopened.get_material(user["id"], material_id)["title"] == "Materi Tes"
    assert any(item["id"] == device["id"] for item in reopened.list_devices(user["id"]))
