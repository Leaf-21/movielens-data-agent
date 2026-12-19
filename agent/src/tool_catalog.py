#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
分析工具目录（供大模型 function calling 使用）

从 agent/config/analysis.json + agent/tools/registry.py 动态生成 OpenAI 风格
工具 schema，覆盖全部已登记分析算法：
  clustering / classification / dimensionality_reduction /
  graph_mining / link_analysis / recommendation

工具名沿用 registry.tool_name(category, algorithm)，如 clustering_kmeans。
参数范围来自 analysis.json 的 allowed_parameters（含算法条目级白名单），
不在代码里重复维护第二份参数真源。
"""

import os
import sys

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)
_TOOLS_DIR = os.path.join(os.path.dirname(_SRC_DIR), 'tools')
for _p in (_TOOLS_DIR, os.path.join(_TOOLS_DIR, 'clustering')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402
import registry  # noqa: E402
from common import AnalysisError, INVALID_REQUEST  # noqa: E402

CATEGORY_LABELS = {
    'clustering': '聚类',
    'classification': '分类',
    'dimensionality_reduction': '降维',
    'graph_mining': '图挖掘',
    'link_analysis': '链接分析',
    'recommendation': '推荐',
}

# 所有分析类别（URL slug -> 内部类别），供 API 与测试核对
URL_CATEGORY_ALL = {
    'clustering': 'clustering',
    'classification': 'classification',
    'dimensionality-reduction': 'dimensionality_reduction',
    'graph-mining': 'graph_mining',
    'link-analysis': 'link_analysis',
    'recommendation': 'recommendation',
}


def _str(desc):
    return {'type': 'string', 'description': desc}


def _int(desc, minimum=None, maximum=None):
    out = {'type': 'integer', 'description': desc}
    if minimum is not None:
        out['minimum'] = minimum
    if maximum is not None:
        out['maximum'] = maximum
    return out


def _int_array(desc):
    return {'type': 'array', 'items': {'type': 'integer'},
            'description': desc}


def _string_array(desc):
    return {'type': 'array', 'items': {'type': 'string'},
            'description': desc}


def _category_fields(category, acfg):
    """该类别的公共输入字段 schema 与 required 列表。"""
    dv = acfg.get('input', {}).get('data_version')
    pv = acfg.get('profile_version')
    gv = (acfg.get('graph') or {}).get('graph_version')
    version_fields = {
        'data_version': _str('数据版本；默认 %s，不要编造未登记版本' % dv),
        'profile_version': _str('画像版本；默认 %s' % pv),
    }
    graph_fields = {
        'graph_version': _str('知识图谱版本；默认 %s，不要编造未登记版本' % gv),
        'projection_version': _str('图投影版本（可选，通常留空以复用登记口径）'),
        'projection_parameters': {
            'type': 'object',
            'description': '投影参数（可选；通常留空以使用登记默认值）',
        },
    }
    if category == 'clustering':
        props = {
            'user_ids': _int_array('要查询/聚类的目标用户 ID 列表（从用户输入中提取，不得编造）'),
        }
        props.update(version_fields)
        return props, ['user_ids']
    if category == 'classification':
        props = {
            'user_id': _int('目标用户 ID（从用户输入中提取，不得编造）', 1),
            'movie_id': _int('目标电影 ID（从用户输入中提取，不得编造）', 1),
        }
        props.update(version_fields)
        return props, ['user_id', 'movie_id']
    if category == 'dimensionality_reduction':
        props = {
            'user_ids': _int_array('目标用户 ID 列表；不传表示使用全部已登记拟合画像用户'),
        }
        props.update(version_fields)
        return props, []
    if category == 'graph_mining':
        props = {
            'target_movie_id': _int('目标电影 ID（可选）', 1),
            'target_community_id': _int('目标社区 ID（可选）', 0),
            'scope': {'type': 'string', 'enum': ['all_movies'],
                      'description': '分析范围，当前只支持 all_movies'},
        }
        props.update(graph_fields)
        props.update(version_fields)
        return props, []
    if category == 'link_analysis':
        props = {
            'target_movie_id': _int('种子电影 ID（三选一）', 1),
            'target_user_id': _int('种子用户 ID（三选一）', 1),
            'topic': _str('主题类型种子（三选一），例如 Action'),
            'top_k': _int('返回排名数量（可选）', 1, 100),
        }
        props.update(graph_fields)
        props.update(version_fields)
        return props, []
    if category == 'recommendation':
        props = {
            'user_id': _int('要获得推荐的用户 ID（从用户输入中提取，不得编造）', 1),
            'top_k': _int('返回推荐数量，默认 10', 1, 100),
            'exclude_movie_ids': _int_array('需要排除的电影 ID 列表（可选）'),
        }
        props.update(graph_fields)
        props.update(version_fields)
        return props, ['user_id']
    return dict(version_fields), []


def effective_allowed_parameters(category, algorithm, acfg=None):
    """某算法允许模型覆盖的参数范围：顶层 allowed_parameters 优先，
    其次算法条目自带的 allowed_parameters。"""
    acfg = acfg or config.load_analysis()
    top = (acfg.get('allowed_parameters') or {}).get(algorithm)
    if isinstance(top, dict) and top:
        return top
    entry = (((acfg.get('algorithms') or {}).get(category) or {})
             .get(algorithm) or {})
    ent = entry.get('allowed_parameters')
    return ent if isinstance(ent, dict) else {}


def _range_schema(lo, hi, default=None):
    is_int = (isinstance(lo, int) and isinstance(hi, int)
              and not isinstance(lo, bool) and not isinstance(hi, bool))
    out = {'type': 'integer' if is_int else 'number',
           'minimum': lo, 'maximum': hi}
    desc = '允许范围 [%s, %s]' % (lo, hi)
    if default is not None:
        desc += '；默认 %s' % (default,)
    out['description'] = desc
    return out


def _parameters_property(category, algorithm, acfg, entry):
    allowed = effective_allowed_parameters(category, algorithm, acfg)
    defaults = entry.get('parameters') if isinstance(entry.get('parameters'), dict) else {}
    props = {}
    for name, bounds in allowed.items():
        if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
            continue
        props[name] = _range_schema(bounds[0], bounds[1], defaults.get(name))
    if not props:
        return None
    return {
        'type': 'object',
        'properties': props,
        'additionalProperties': False,
        'description': '算法参数（可选；只允许给定范围，未填使用登记默认值）',
    }


def tool_input_schema(category, algorithm, acfg=None):
    """返回某分析工具的 JSON Schema（OpenAI function parameters）。"""
    acfg = acfg or config.load_analysis()
    entry = registry.require(category, algorithm, acfg)
    props, required = _category_fields(category, acfg)
    params_prop = _parameters_property(category, algorithm, acfg, entry)
    if params_prop is not None:
        props['parameters'] = params_prop
    return {
        'type': 'object',
        'properties': props,
        'required': list(required),
        'additionalProperties': False,
    }


def tool_description(category, algorithm, acfg=None):
    acfg = acfg or config.load_analysis()
    entry = registry.require(category, algorithm, acfg)
    label = CATEGORY_LABELS.get(category, category)
    parts = ['%s分析工具 %s（类别 %s，算法 %s）'
             % (label, registry.tool_name(category, algorithm),
                category, algorithm)]
    if entry.get('selection_rule'):
        parts.append('适用规则：%s' % entry['selection_rule'])
    if entry.get('algorithm_source'):
        parts.append('依据：%s' % entry['algorithm_source'])
    defaults = entry.get('parameters')
    if isinstance(defaults, dict) and defaults:
        usable = {k: v for k, v in defaults.items() if k != 'timeout_s'}
        if usable:
            parts.append('登记默认参数：%s' % ', '.join(
                '%s=%s' % (k, usable[k]) for k in sorted(usable)))
    return '。'.join(parts)


def openai_tools(category, acfg=None):
    """生成某类别全部已登记算法的 OpenAI function tool schema 列表。"""
    acfg = acfg or config.load_analysis()
    out = []
    for algo in registry.algorithm_names(category, acfg):
        name = registry.tool_name(category, algo)
        out.append({
            'type': 'function',
            'function': {
                'name': name,
                'description': tool_description(category, algo, acfg),
                'parameters': tool_input_schema(category, algo, acfg),
            },
        })
    return out


def all_openai_tools(acfg=None):
    """全部已登记分析工具（供检查工具覆盖范围/测试）。"""
    acfg = acfg or config.load_analysis()
    out = []
    for category in URL_CATEGORY_ALL.values():
        out.extend(openai_tools(category, acfg))
    return out


CLEANING_TOOL_NAME = 'cleaning_pipeline'
DIM_ORDER = ('accurate', 'complete', 'unique', 'up_to_date', 'consistent')


def cleaning_tool(acfg=None):
    """迭代一数据质量评估/清洗流水线的虚拟工具 schema（统一自然语言入口使用）。"""
    acfg = acfg or config.load_analysis()
    rcfg = config.load_rules()
    return {
        'type': 'function',
        'function': {
            'name': CLEANING_TOOL_NAME,
            'description': (
                'MovieLens 数据治理流水线（Hadoop）：对原始数据执行五维质量评估；'
                'do_clean=true 时还会执行清洗（去重/隔离/规范化）并做清洗后评分与前后对比，'
                'do_clean=false 时只做清洗前评估、不改动数据。'),
            'parameters': {
                'type': 'object',
                'properties': {
                    'do_clean': {
                        'type': 'boolean',
                        'description': '是否需要执行数据清洗；用户只要评估/检查质量时为 false',
                    },
                    'focus_dimensions': {
                        'type': 'array',
                        'items': {'type': 'string', 'enum': list(DIM_ORDER)},
                        'description': '用户明确关注的质量维度（可选；只影响解释侧重）',
                    },
                    'data_version': {
                        'type': 'string',
                        'description': '数据版本；默认 %s，不要编造未登记版本'
                                       % rcfg.get('input_version'),
                    },
                    'rule_version': {
                        'type': 'string',
                        'description': '清洗规则版本；默认 %s（或不传使用 default）'
                                       % rcfg.get('rule_version'),
                    },
                },
                'required': ['do_clean'],
                'additionalProperties': False,
            },
        },
    }


def harness_tools():
    """迭代四 Harness 单类型工具 schema（自动路由可见）。

    与旧版 dimensionality_reduction_pca / clustering_kmeans 不同：这两个工具
    以电影类型 genre 为单位，使用 iteration4 画像 profile-iter4-v1 / split-iter4-v1，
    由 Harness 标准模式或 PTC 模式执行。
    """
    from harness.registry import ALLOWED_GENRES
    common_props = {
        'genre': {
            'type': 'string', 'enum': list(ALLOWED_GENRES),
            'description': '单个电影类型（一次只允许一个 genre）',
        },
        'data_version': {
            'type': 'string',
            'description': '数据版本，固定为 movielens-1m-v2-clean-v1',
        },
        'profile_version': {
            'type': 'string',
            'description': '迭代四画像版本，固定为 profile-iter4-v1',
        },
        'split_id': {
            'type': 'string',
            'description': '迭代四全局划分版本，固定为 split-iter4-v1',
        },
        't1': {
            'type': 'integer',
            'description': '训练期截止时间，固定为 974862386',
        },
    }
    def _tool(name, desc):
        return {
            'type': 'function',
            'function': {
                'name': name,
                'description': desc,
                'parameters': {
                    'type': 'object',
                    'properties': common_props,
                    'required': ['genre', 'data_version', 'profile_version',
                                 'split_id', 't1'],
                    'additionalProperties': False,
                },
            },
        }
    return [
        _tool(
            'evaluate_pca_for_genre',
            '迭代四 PCA 单类型降维评估（Harness 标准/PTC 实验）：按单一电影类型 genre '
            '对偏好用户执行 18 维高分占比画像 PCA 评估；一次只传一个 genre，批量十类型需'
            '按类型调用十次。适用于 PCA 专项（Action）或十类型批量降维实验。'),
        _tool(
            'evaluate_kmeans_for_genre',
            '迭代四 K-means 单类型聚类评估（Harness 标准/PTC 实验）：按单一电影类型 '
            'genre 对高分次数 >=5 的偏好用户执行 K-means 聚类评估；一次只传一个 genre，'
            '批量十类型需按类型调用十次。适用于 K-means 专项（Action）或十类型批量聚类实验。'),
    ]


HARNESS_TOOL_NAMES = ('evaluate_pca_for_genre', 'evaluate_kmeans_for_genre')
HARNESS_TOOL_CATEGORY = {
    'evaluate_pca_for_genre': 'dimensionality_reduction',
    'evaluate_kmeans_for_genre': 'clustering',
}


def unified_tools(acfg=None):
    """统一自然语言入口可用工具：数据治理流水线 + 全部已登记分析工具 + 迭代四单类型工具。"""
    acfg = acfg or config.load_analysis()
    return [cleaning_tool(acfg)] + all_openai_tools(acfg) + harness_tools()


def resolve_analysis_tool(tool_name, acfg=None):
    """全类别反查工具名 -> (category, algorithm)；未找到返回 (None, None)。"""
    acfg = acfg or config.load_analysis()
    for category in URL_CATEGORY_ALL.values():
        algo = resolve_tool(category, tool_name, acfg)
        if algo is not None:
            return category, algo
    return None, None


def validate_cleaning_arguments(args):
    if not isinstance(args, dict):
        raise AnalysisError('INVALID_TOOL_CALL', '工具参数必须是 JSON 对象')
    allowed = {'do_clean', 'focus_dimensions', 'data_version', 'rule_version'}
    unknown = sorted(set(args) - allowed)
    if unknown:
        raise AnalysisError(
            'INVALID_TOOL_CALL',
            '工具 %s 收到未定义参数: %s；允许字段: %s'
            % (CLEANING_TOOL_NAME, unknown, sorted(allowed)),
            {'unknown': unknown, 'allowed': sorted(allowed)})
    if 'do_clean' not in args or not isinstance(args['do_clean'], bool):
        raise AnalysisError('INVALID_TOOL_CALL',
                            '工具 %s 的 do_clean 必须是布尔值' % CLEANING_TOOL_NAME)
    focus = args.get('focus_dimensions')
    if focus is not None:
        if not isinstance(focus, list) or any(
                not isinstance(x, str) or x not in DIM_ORDER for x in focus):
            raise AnalysisError('INVALID_TOOL_CALL',
                                'focus_dimensions 必须是五维枚举字符串数组')
    for k in ('data_version', 'rule_version'):
        if args.get(k) is not None and not isinstance(args[k], str):
            raise AnalysisError('INVALID_TOOL_CALL', '%s 必须是字符串' % k)
    return dict(args)


def resolve_tool(category, tool_name, acfg=None):
    """工具名 -> 算法名；不属于该类别或未登记返回 None。"""
    acfg = acfg or config.load_analysis()
    for algo in registry.algorithm_names(category, acfg):
        if registry.tool_name(category, algo) == tool_name:
            return algo
    return None


def validate_tool_arguments(category, algorithm, args, acfg=None):
    """校验模型给出的 arguments 形状：必须是对象、只含 schema 允许的键、
    必填字段齐全。语义/范围校验仍交给 router/router_v3 的 build_plan。"""
    if not isinstance(args, dict):
        raise AnalysisError('INVALID_TOOL_CALL', '工具参数必须是 JSON 对象')
    schema = tool_input_schema(category, algorithm, acfg)
    props = schema['properties']
    unknown = sorted(set(args) - set(props))
    if unknown:
        raise AnalysisError(
            'INVALID_TOOL_CALL',
            '工具 %s 收到未定义参数: %s；允许字段: %s'
            % (registry.tool_name(category, algorithm), unknown, sorted(props)),
            {'unknown': unknown, 'allowed': sorted(props)})
    missing = [k for k in schema.get('required', []) if k not in args or args[k] is None]
    if missing:
        raise AnalysisError(
            'INVALID_TOOL_CALL',
            '工具 %s 缺少必填参数: %s'
            % (registry.tool_name(category, algorithm), missing),
            {'missing': missing})
    return dict(args)
