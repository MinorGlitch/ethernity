"""Keep consumers of each design's immutable PDFs on one xdist worker."""

import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Group before xdist reads its marks. Tests using a fixed design carry their own mark.
    for item in items:
        if not isinstance(item, pytest.Function) or "printed_sample" not in item.fixturenames:
            continue
        if hasattr(item, "callspec") and "design" in item.callspec.params:
            item.add_marker(pytest.mark.xdist_group(item.callspec.params["design"]))
