import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "compiler"), str(ROOT.parent / "byterv/test")]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--fasm", type=Path, default=Path("bitstream/byte16.fasm"))
    parser.addoption("--clang", default="clang")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "fabric: simulates the whole eFPGA_top RTL, minutes per case")
    config.addinivalue_line("markers", "spi: loads the bitstream over SPI first, about 10 min")


@pytest.fixture(scope="session")
def fasm(request: pytest.FixtureRequest) -> Path:
    return request.config.getoption("--fasm").resolve()


@pytest.fixture(scope="session")
def clang(request: pytest.FixtureRequest) -> str:
    return request.config.getoption("--clang")
