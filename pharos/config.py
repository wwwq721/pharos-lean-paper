"""Load explicit portable configuration; credentials stay in environment variables."""
from __future__ import annotations

import os
from pathlib import Path

from pharos.core._util import decode_json


def load(path=None, *, root=None):
    location = path or os.environ.get('PHAROS_CONFIG')
    if location is None:
        default = Path(__file__).resolve().parent.parent / 'config' / 'pharos.json'
        location = default if default.is_file() else None
    config = decode_json(Path(location).read_text(encoding='utf-8-sig')) if location else {}
    if not isinstance(config, dict):
        raise ValueError('Configuration must be a JSON object')
    if root is not None:
        config['data_root'] = os.path.abspath(root)
    if not config.get('data_root'):
        config['data_root'] = os.environ.get('PHAROS_DATA_ROOT')
    if not config.get('data_root'):
        raise ValueError('Set data_root in configuration or PHAROS_DATA_ROOT')
    if not isinstance(config['data_root'], str) or not config['data_root'].strip():
        raise ValueError('data_root must be a nonempty path')
    if any(config.get(key, 'host_agent') not in ('host_agent', 'model_api')
           for key in ('default_executor', 'review_executor')):
        raise ValueError('Only host_agent and model_api are supported')
    model = config.get('model_api', {})
    if not isinstance(model, dict):
        raise ValueError('model_api must be a JSON object')
    if 'api_key_env' in model and (not isinstance(model['api_key_env'], str) or not model['api_key_env'].strip()):
        raise ValueError('model_api.api_key_env must name an environment variable')
    lean_environment = config.get('lean_environment', {})
    if not isinstance(lean_environment, dict):
        raise ValueError('lean_environment must be a JSON object')
    settings = {}
    for key, value in lean_environment.items():
        if not key.startswith('PHAROS_LEAN_') or '=' in key or '\0' in key:
            raise ValueError('Only PHAROS_LEAN_* environment options are accepted here')
        text = str(value)
        if '\0' in text:
            raise ValueError('Invalid Lean environment value')
        settings[key] = text
    previous = {}
    try:
        for key, value in settings.items():
            old = os.environ.get(key)
            os.environ[key] = value
            previous[key] = old
    except (OSError, ValueError):
        # The OS can reject an otherwise valid setting, such as an oversized Windows value.
        for key, old in previous.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        raise
    return config
