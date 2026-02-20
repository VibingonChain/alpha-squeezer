"""Shared pytest configuration for Alpha Squeezer tests."""
import pytest


def pytest_addoption(parser):
    parser.addoption(
        "--run-network",
        action="store_true",
        default=False,
        help="Run tests that require network + API key",
    )


def pytest_configure(config):
    config.addinivalue_line("markers", "network: requires network and/or GEMINI_API_KEY")


def pytest_collection_modifyitems(config, items):
    if not config.getoption("--run-network"):
        skip = pytest.mark.skip(reason="needs --run-network flag")
        for item in items:
            if "network" in item.keywords:
                item.add_marker(skip)
