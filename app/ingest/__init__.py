"""Turning untrusted files and pasted text into plain text plus structure."""


class ImportProblem(ValueError):
    """A file we cannot import. The message is written for the user."""
