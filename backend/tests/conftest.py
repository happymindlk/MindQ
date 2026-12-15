import os

# Settings default DEBUG=False (safe for deploys). Tests use the local example
# secrets, so pin DEBUG on before the app (and its Settings) is imported.
os.environ.setdefault("DEBUG", "true")

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from app.jobs.settings import set_arq_pool_for_tests
from app.main import app


@pytest.fixture(autouse=True)
def _arq_pool_isolated():
    """Keep unit tests off a live Redis pool unless a test opts in."""
    set_arq_pool_for_tests(None)
    yield
    set_arq_pool_for_tests(None)


@pytest.fixture(autouse=True)
def _report_heal_state_isolated():
    """Synthesis locks / retry markers live in process memory without Redis."""
    from app.services.jd_scoring import reset_synthesis_run_locks
    from app.services.report_readiness import reset_report_retry_marks

    reset_report_retry_marks()
    reset_synthesis_run_locks()
    yield
    reset_report_retry_marks()
    reset_synthesis_run_locks()


@pytest_asyncio.fixture
async def async_client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
