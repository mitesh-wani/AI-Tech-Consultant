# Why: verifies the shared RPM throttle spacing and 429 retryDelay parsing using a fake clock.

import asyncio

from app.llm import _extract_retry_delay, acquire_throttle, reset_throttle


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


async def test_throttle_spaces_calls_with_fake_clock() -> None:
    reset_throttle()
    clock = FakeClock()

    await asyncio.gather(
        acquire_throttle(rpm=12, clock=clock.now, sleeper=clock.sleep),
        acquire_throttle(rpm=12, clock=clock.now, sleeper=clock.sleep),
        acquire_throttle(rpm=12, clock=clock.now, sleeper=clock.sleep),
    )

    assert clock.sleeps == [5.0, 5.0]
    assert clock.t == 110.0
    reset_throttle()


def test_extract_retry_delay_parses_or_defaults() -> None:
    assert _extract_retry_delay(RuntimeError("429 RESOURCE_EXHAUSTED retryDelay: '18s'")) == 20.0
    assert _extract_retry_delay(RuntimeError("429 Too Many Requests")) == 27.0
