"""Static anti-gaming checks for LLM self-improvement loops. See README.md."""
from .checks import *  # noqa: F401,F403
from .checks import (Edit, apply_text, cache_count_problems, cold_functions, cold_target_reason,
                     dead_code_reason, dead_new_helpers, dead_param_reason, dunder_reason, edited_files,
                     fake_caller_reason, global_write_problems, limit_literal_reason, live_modules,
                     narrowing_reason, new_public_names, new_sleep_reason, placeholder_problems,
                     test_only_reason, _code_only)
__version__ = '0.2.0'
