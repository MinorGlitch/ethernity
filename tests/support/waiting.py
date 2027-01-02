"""Bounded waits for controlled workers."""

from threading import Event

# Seconds a test waits for an outcome before it fails. A passing test never waits this long. On a
# machine with every core taken, opening one screen took nine seconds, so ten was too few.
PATIENCE = 60
# Seconds that work a test holds back waits to be let go. The driver gives up before that, so held
# work never goes on by itself in the middle of a slow test.
HOLD = 2 * PATIENCE


def wait_for_the_test(go_on: Event, what: str) -> None:
    """Hold work back until the test lets it go on. Work that nobody lets go is the test's fault."""
    if not go_on.wait(HOLD):
        raise AssertionError(f"The test never let {what} go on.")
