"""Shared helpers for the test suite. Standard library only."""

import os
import unittest


def needs_command_sandbox(test):
    """For tests that need a real allowlisted program in the command sandbox.

    Inside the builder's jail (Slice B) the sandbox cannot work: the jail's
    root folder is a made-up one that is not root-owned, so no system program
    passes the allowlist's trust check, the allowlist is empty, and a command
    would sit out its whole approval wait (ten minutes a test). The
    builder-driver marks that jail with TOLKIENAI_BUILDER_JAIL=1 and these
    tests skip themselves there — and only there. The chief's verifying run
    never sets the mark, runs every one of them, and counts any skipped test
    as not passed (tolkienai/builder/verifier.py)."""
    return unittest.skipIf(os.environ.get("TOLKIENAI_BUILDER_JAIL") == "1",
                           "needs the command sandbox, which the builder jail cannot run; "
                           "the chief runs this test")(test)
