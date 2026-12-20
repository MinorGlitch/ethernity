"""A crash report must not print the secrets the app is holding."""

import asyncio

import pytest

from ethernity.app.application import EthernityApp

_SECRET = "correct horse battery staple"


def test_fatal_traceback_reports_the_error_without_local_variables(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail() -> None:
        passphrase = _SECRET
        raise RuntimeError(f"unexpected failure after {len(passphrase)} characters")

    async def run() -> None:
        app = EthernityApp()
        with pytest.raises(RuntimeError, match="unexpected failure"):
            async with app.run_test() as pilot:
                app.call_later(fail)
                await pilot.pause()

    asyncio.run(run())
    report = capsys.readouterr().err

    assert "RuntimeError: unexpected failure after 28 characters" in report
    assert "in fail" in report
    assert _SECRET not in report
    assert "locals" not in report
