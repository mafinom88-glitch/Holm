import pytest
from pydantic import ValidationError

from holm.config import Settings


def test_autonomous_scan_batch_settings_have_safe_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.crypto_symbols_per_cycle == 12
    assert settings.fx_symbols_per_cycle == 1
    assert settings.fx_scan_interval_seconds == 900


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("crypto_symbols_per_cycle", 0),
        ("crypto_symbols_per_cycle", 101),
        ("fx_symbols_per_cycle", 0),
        ("fx_symbols_per_cycle", 11),
    ],
)
def test_autonomous_scan_batch_settings_are_bounded(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: value})
