"""What one test makes the shared request code remember of a source, or leaves in the place of its network call, must not reach the next one."""
import unittest

from readers import _http

_run, _transport, _sleep = unittest.TestCase.run, _http._transport, _http._sleep


def run(self, result=None):
    _http.forget()
    _http._transport, _http._sleep = _transport, _sleep     # leaving a checks.reserves.Tape puts its own there
    return _run(self, result)


unittest.TestCase.run = run
