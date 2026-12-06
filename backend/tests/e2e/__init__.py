"""Isolated, budgeted real-provider E2E support.

Nothing in this package is imported by the application or the worker. The
fake-only tests in this directory are safe to run with the normal suite; the
real-provider runner is a separate, explicitly gated module.
"""
