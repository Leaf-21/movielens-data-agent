# -*- coding: utf-8 -*-
"""迭代四 Harness / PTC 骨架（成员C）。"""

from .registry import (
    ALLOWED_GENRES, BATCH_GENRES, INJECTED_FIELDS, SHARED_INPUT_FIELDS,
    TOOL_NAMES, ToolInputError,
    ToolNotAllowedError, ToolRegistry, build_default_registry,
    output_uri_for,
)
from .adapter import HarnessAdapter, make_error_envelope
from .usage import (
    UsageRecorder, extract_usage_record, summarize_usage,
    write_usage_outputs,
)
from .prompts import (
    PROMPT_SPECS, PromptIntegrityError, load_prompt_template, render_prompt,
    render_prompt_template, resolve_prompt_text, save_prompt,
)
from .standard import run_standard_experiment
from .ptc import (
    PtcValidationError, build_ptc_interface_text, execute_ts_program,
    extract_ts_code, run_ptc_experiment, validate_ts_source,
)
from .mock_tools import MockToolSet, build_mock_handlers

__all__ = [
    'ALLOWED_GENRES', 'BATCH_GENRES', 'INJECTED_FIELDS',
    'SHARED_INPUT_FIELDS', 'TOOL_NAMES', 'ToolInputError',
    'ToolNotAllowedError', 'ToolRegistry', 'build_default_registry',
    'output_uri_for', 'HarnessAdapter', 'make_error_envelope',
    'UsageRecorder', 'extract_usage_record', 'summarize_usage',
    'write_usage_outputs', 'PROMPT_SPECS', 'PromptIntegrityError',
    'load_prompt_template', 'render_prompt', 'render_prompt_template',
    'resolve_prompt_text', 'save_prompt', 'run_standard_experiment',
    'PtcValidationError', 'build_ptc_interface_text', 'execute_ts_program',
    'extract_ts_code', 'run_ptc_experiment', 'validate_ts_source',
    'MockToolSet', 'build_mock_handlers',
]
