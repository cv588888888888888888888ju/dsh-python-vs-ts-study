"""Standalone autofix package for dsh-pythonptc."""

from .bash_string_guard import guard_python_bash_strings
from .gate import RepairResult, verify_python_repair
from .heredoc_guard import guard_bash_heredoc
from .pipeline import preprocess_bash, preprocess_python

__all__ = [
    "RepairResult",
    "guard_bash_heredoc",
    "guard_python_bash_strings",
    "preprocess_bash",
    "preprocess_python",
    "verify_python_repair",
]
