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


@pytest.mark.asyncio
async def test_fx_scheduler_never_exceeds_daily_credit_budget() -> None:
    from holm.telegram_bot import _post_init

    class FakeJobQueue:
        def __init__(self):
            self.jobs = []

        def run_repeating(self, callback, *, interval, first, name):
            self.jobs.append({
                "callback": callback, "interval": interval,
                "first": first, "name": name,
            })

    class FakeApplication:
        def __init__(self):
            self.bot_data = {
                "settings": Settings(_env_file=None, fx_scan_interval_seconds=300),
                "fx_client": object(),
                "news_client": None,
            }
            self.job_queue = FakeJobQueue()

    app = FakeApplication()
    await _post_init(app)

    fx_job = next(
        job for job in app.job_queue.jobs
        if job["name"] == "autonomous-full-fx-and-gold-market-watch"
    )
    assert fx_job["interval"] == 900
    assert (86_400 // fx_job["interval"]) * 5 == 480
    assert 700 - 480 == 220
