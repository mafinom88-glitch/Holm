from holm.state import StateStore


def test_state_store_persists_json_values(tmp_path):
    path = tmp_path / "holm.sqlite3"
    first = StateStore(str(path))
    first.set("active", {"BTCUSDT": {"status": "WAITING_FOR_ENTRY"}})
    first.set("closed", ["old-plan"])
    first.close()

    second = StateStore(str(path))
    assert second.get("active") == {
        "BTCUSDT": {"status": "WAITING_FOR_ENTRY"}
    }
    assert second.get("closed") == ["old-plan"]
    assert second.get("missing", {}) == {}
    second.close()
