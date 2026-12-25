import pytest

from osmetrics_mcp.data import default_dataset


@pytest.fixture(scope="session")
def ds():
    return default_dataset()


@pytest.fixture
def anyio_backend():
    return "asyncio"
