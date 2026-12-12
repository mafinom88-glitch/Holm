import pytest

from holm.safety import ReadOnlyViolation, assert_read_only, safety_status


def test_read_only_status_disables_all_money_movement():
    status = safety_status()
    assert status["mode"] == "READ_ONLY"
    assert status["order_execution"] is False
    assert status["order_modification"] is False
    assert status["position_closing"] is False
    assert status["withdrawals"] is False
    assert status["transfers"] is False


@pytest.mark.parametrize("capability", [
    "place_order", "cancel_order", "modify_order", "close_position", "withdraw", "transfer"
])
def test_forbidden_capabilities_raise(capability):
    with pytest.raises(ReadOnlyViolation):
        assert_read_only(capability)
