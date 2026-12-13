"""Tests never touch the user's real ~/.deskpilot (audit log, timeline, issues log, settings, shared server).

DESKPILOT_HOME must be set before any deskpilot module is imported: config.HOME is read at import time. A separate
home also gives the shared server its own pipe, so tests can't reach a DeskPilot the user is running.
"""
import os
import shutil
import tempfile

_HOME = tempfile.mkdtemp(prefix="deskpilot-tests-")
os.environ["DESKPILOT_HOME"] = _HOME


def pytest_unconfigure(config):
    shutil.rmtree(_HOME, ignore_errors=True)
