"""VeriCC Phase 4 Step 1: Zero-LLM deterministic code autofix & completion."""

from .gate import GateVerdict, RepairResult, verify_python_repair
from .auto_import import auto_import_python
from .syntax_repair import repair_python_syntax
from .heredoc_guard import guard_bash_heredoc
from .diag_complete import build_diagnostic_card
from .pipeline import preprocess_python, preprocess_bash
try:
    from .pattern_learner import LearnedPattern, ObserveResult, PatternLearner
except ImportError:
    pass
from .history_miner import (
    HistoryMiner,
    contains_sensitive_content,
    discover_sessions,
    extract_retry_pairs,
)
from .rust_fixer import RustFixReport, RustSpanPatch, fix_rust_crate
from .neural_repair import (
    NeuralRepairOutcome,
    propose_neural_repair,
    verify_neural_patch,
)

__all__ = [
    "GateVerdict",
    "RepairResult",
    "verify_python_repair",
    "auto_import_python",
    "repair_python_syntax",
    "guard_bash_heredoc",
    "build_diagnostic_card",
    "preprocess_python",
    "preprocess_bash",
    "LearnedPattern",
    "ObserveResult",
    "PatternLearner",
    "RustFixReport",
    "RustSpanPatch",
    "fix_rust_crate",
]
