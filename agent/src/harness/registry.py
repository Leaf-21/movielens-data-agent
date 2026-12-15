#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
迭代四 Harness 工具注册表与输入契约（成员C）

- 白名单只包含两个单类型业务工具：
    evaluate_pca_for_genre / evaluate_kmeans_for_genre
- 两种模式（STANDARD / PTC）共用同一个 ToolRegistry 与 schema 校验。
- 模型/程序输入只允许 5 个任务字段：genre, data_version, profile_version, split_id, t1；
  experiment_run_id 与 output_uri 由 Harness 适配器注入，不由模型/程序自拟。
- 不接受 genres 多类型入参；genre 只允许规范冻结的十种批量类型之一。
"""

ALLOWED_GENRES = (
    'Action', 'Adventure', 'Animation', 'Comedy', 'Crime',
    'Drama', 'Horror', 'Romance', 'Sci-Fi', 'Thriller',
)
BATCH_GENRES = ALLOWED_GENRES

TOOL_NAMES = ('evaluate_pca_for_genre', 'evaluate_kmeans_for_genre')

SHARED_INPUT_FIELDS = (
    'genre', 'data_version', 'profile_version', 'split_id', 't1',
)
INJECTED_FIELDS = ('experiment_run_id', 'output_uri')

TOOL_DESCRIPTIONS = {
    'evaluate_pca_for_genre': (
        '对单一电影类型生成 18 维高分占比画像的 PCA 降维专项评估，'
        '保存完整报告与明细并返回统一信封。一次只能传入一个 genre。'),
    'evaluate_kmeans_for_genre': (
        '对单一电影类型生成 18 维高分占比画像的 K-means 聚类专项评估，'
        '保存完整报告与明细并返回统一信封。一次只能传入一个 genre。'),
}


class ToolInputError(ValueError):
    """入参/白名单校验失败（统一映射到 INVALID_INPUT）。"""

    code = 'INVALID_INPUT'

    def __init__(self, message, details=None):
        super(ToolInputError, self).__init__(message)
        self.message = message
        self.details = details or {}

    def to_error(self):
        return {'code': self.code, 'message': self.message,
                'details': self.details}


class ToolNotAllowedError(ToolInputError):
    code = 'TOOL_NOT_ALLOWED'


class ToolSpec(object):
    def __init__(self, name, description, handler=None, version=None):
        self.name = name
        self.description = description
        self.handler = handler
        self.version = version or 'harness-contract-v1'

    def model_schema(self):
        """OpenAI 兼容的 function tool schema（不暴露注入字段）。"""
        return {
            'type': 'function',
            'function': {
                'name': self.name,
                'description': self.description,
                'parameters': {
                    'type': 'object',
                    'properties': {
                        'genre': {
                            'type': 'string',
                            'enum': list(ALLOWED_GENRES),
                            'description': '单个电影类型',
                        },
                        'data_version': {'type': 'string'},
                        'profile_version': {'type': 'string'},
                        'split_id': {'type': 'string'},
                        't1': {
                            'type': 'integer',
                            'description': '训练数据时间边界（epoch 秒）',
                        },
                    },
                    'required': list(SHARED_INPUT_FIELDS),
                    'additionalProperties': False,
                },
            },
        }


class ToolRegistry(object):
    """工具白名单 + 共享输入 schema 校验。"""

    def __init__(self):
        self._specs = {}

    def register(self, name, description=None, handler=None, version=None):
        if name not in TOOL_NAMES:
            raise ValueError('工具不在迭代四白名单内: %r' % (name,))
        self._specs[name] = ToolSpec(
            name, description or TOOL_DESCRIPTIONS.get(name, ''),
            handler=handler, version=version)
        return self._specs[name]

    def names(self):
        return list(self._specs.keys())

    def is_allowed(self, name):
        return isinstance(name, str) and name in self._specs

    def get(self, name):
        return self._specs.get(name)

    def require(self, name):
        if not self.is_allowed(name):
            raise ToolNotAllowedError(
                '工具不在白名单内: %r' % (name,),
                {'tool_name': name, 'allowed_tools': self.names()})
        return self._specs[name]

    def handler_for(self, name):
        spec = self.require(name)
        return spec.handler

    def validate_input(self, tool_name, raw_input):
        """校验模型/程序传入的 5 个任务字段，返回规范化副本。"""
        self.require(tool_name)
        if not isinstance(raw_input, dict):
            raise ToolInputError('工具入参必须为对象',
                                 {'tool_name': tool_name})
        if 'genres' in raw_input:
            raise ToolInputError(
                '不接受 genres 多类型入参；每次只允许一个 genre',
                {'tool_name': tool_name, 'genres': raw_input.get('genres')})
        allowed = set(SHARED_INPUT_FIELDS)
        unknown = sorted(k for k in raw_input if k not in allowed)
        if unknown:
            raise ToolInputError(
                '入参包含未定义字段: %s' % unknown,
                {'tool_name': tool_name, 'unknown_fields': unknown})
        missing = [k for k in SHARED_INPUT_FIELDS if k not in raw_input]
        if missing:
            raise ToolInputError(
                '入参缺少必需字段: %s' % missing,
                {'tool_name': tool_name, 'missing_fields': missing})
        genre = raw_input.get('genre')
        if not isinstance(genre, str) or genre not in ALLOWED_GENRES:
            raise ToolInputError(
                'genre 不在允许的十种类型内: %r' % (genre,),
                {'tool_name': tool_name, 'genre': genre,
                 'allowed_genres': list(ALLOWED_GENRES)})
        normalized = {'genre': genre}
        for key in ('data_version', 'profile_version', 'split_id'):
            val = raw_input.get(key)
            if not isinstance(val, str) or not val.strip():
                raise ToolInputError(
                    '%s 必须为非空字符串' % key,
                    {'tool_name': tool_name, 'field': key})
            normalized[key] = val.strip()
        t1 = raw_input.get('t1')
        if isinstance(t1, bool) or not isinstance(t1, int) or t1 <= 0:
            raise ToolInputError(
                't1 必须为 epoch 正整数',
                {'tool_name': tool_name, 't1': t1})
        normalized['t1'] = t1
        return normalized

    def openai_tools(self):
        """提供给标准模式的工具定义（按白名单顺序）。"""
        return [self._specs[name].model_schema()
                for name in self.names()]

    def api_descriptions(self):
        """提供给 PTC TypeScript 程序的可用工具说明。"""
        return [{
            'name': spec.name,
            'description': spec.description,
            'input_schema': spec.model_schema()['function']['parameters'],
        } for spec in (self._specs[n] for n in self.names())]


def build_default_registry(handlers=None):
    """构建默认白名单注册表；handlers 为 {tool_name: callable(payload)->dict}。"""
    handlers = handlers or {}
    registry = ToolRegistry()
    for name in TOOL_NAMES:
        registry.register(name, TOOL_DESCRIPTIONS[name],
                          handler=handlers.get(name))
    return registry


def output_uri_for(experiment_run_id, tool_name, genre):
    """冻结输出 URI 规则：reports/iter4/<run_id>/<tool_name>/<genre>。"""
    if not isinstance(experiment_run_id, str) or not experiment_run_id.strip():
        raise ToolInputError('experiment_run_id 必须为非空字符串')
    run_id = experiment_run_id.strip()
    if ('/' in run_id or '\\' in run_id or run_id in ('.', '..')
            or '..' in run_id):
        raise ToolInputError('experiment_run_id 不能包含路径分隔或回溯段',
                             {'experiment_run_id': run_id})
    if tool_name not in TOOL_NAMES:
        raise ToolInputError('未知工具名: %r' % (tool_name,),
                             {'tool_name': tool_name})
    if genre not in ALLOWED_GENRES:
        raise ToolInputError('未知类型名: %r' % (genre,), {'genre': genre})
    return 'reports/iter4/%s/%s/%s' % (run_id, tool_name, genre)
