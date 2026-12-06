"""Standalone autofix package for dsh-pythonptc."""

from .auto_import import auto_import_python
from .bash_string_guard import guard_python_bash_strings
from .diag_complete import format_diagnostic_card
from .gate import RepairResult, verify_python_repair
from .heredoc_guard import guard_bash_heredoc
from .pipeline import preprocess_bash, preprocess_python
from .syntax_repair import repair_python_syntax

__all__ = [
    "RepairResult",
    "auto_import_python",
    "format_diagnostic_card",
    "guard_bash_heredoc",
    "guard_python_bash_strings",
    "preprocess_bash",
    "preprocess_python",
    "repair_python_syntax",
    "verify_python_repair",
]
