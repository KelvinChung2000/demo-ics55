import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT.parent / "byterv/test")]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--fasm", type=Path, default=Path("bitstream/byterv24.fasm"))


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "fabric: simulates the whole eFPGA_top RTL, minutes per case")
    config.addinivalue_line("markers", "spi: loads the bitstream over SPI first, about 9 min")


@pytest.fixture(scope="session")
def fasm(request: pytest.FixtureRequest) -> Path:
    return request.config.getoption("--fasm").resolve()
