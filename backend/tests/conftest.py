"""Test-wide settings.

The app reads .env, so a real LLM key may be present. Tests must stay deterministic, offline and free, so the LLM is switched
off for the whole suite. Tests that exercise the LLM path use a fake client. To run against a real provider on purpose:
LOGPULSE_TEST_LLM=1.
"""
import os

if os.environ.get("LOGPULSE_TEST_LLM") != "1":
    os.environ["LOGPULSE_LLM"] = "off"
