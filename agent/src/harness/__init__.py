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
from .model_client import (
    default_model_id, make_model_call, model_identity,
    to_openai_compatible_response,
)
from .real_tools import (
    ALLOWED_STATUSES, REQUIRED_ENVELOPE_FIELDS, ToolChannelError,
    build_real_registry, describe_real_tool_status, load_tool_handlers,
    make_callable_handler, make_command_handler, validate_tool_envelope,
)
from .experiment import (
    ExperimentConfigError, build_experiment_config,
    default_frozen_config_path, load_frozen_config, pair_experiments,
    run_experiment, validate_pair_configs, verify_frozen_prompt_hashes,
)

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
    'default_model_id', 'make_model_call', 'model_identity',
    'to_openai_compatible_response',
    'ALLOWED_STATUSES', 'REQUIRED_ENVELOPE_FIELDS', 'ToolChannelError',
    'build_real_registry', 'describe_real_tool_status', 'load_tool_handlers',
    'make_callable_handler', 'make_command_handler', 'validate_tool_envelope',
    'ExperimentConfigError', 'build_experiment_config',
    'default_frozen_config_path', 'load_frozen_config', 'pair_experiments',
    'run_experiment', 'validate_pair_configs',
    'verify_frozen_prompt_hashes',
]
