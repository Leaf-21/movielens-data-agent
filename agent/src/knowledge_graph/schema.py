#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识图谱 schema：实体、关系、来源字段的唯一定义（成员A，I3-02）。

本模块是**唯一真源**：builder / validate / 工具 / 测试全部从这里取常量，
不允许各自手写实体名或关系名（避免"两处漂移"）。

schema 依据（三处一致）
----------------------
1. ``成员A_知识图谱与推荐任务书.md §3.1`` 最小 schema 表；
2. ``迭代三数据图谱与实验规范.md §3`` 最小图模型；
3. ``成员A_开工前信息汇总与可执行任务清单.md §6`` 的草案（Genre 独立节点
   的结论由 KGAT 论文的高阶路径要求反推得出，见该文件 §7.3.2）。

相对草案的三点确定（草案里标注"待拍板"，这里按文档内已给出的理由定稿）
--------------------------------------------------------------------
- 关系名用 ``HAS_GENRE``，不用作业七的 ``BELONGS_TO``（草案 §3.3 结论）。
- ``Genre`` 是独立节点（KGAT 高阶路径 ``User-RATED->Movie-HAS_GENRE->Genre
  <-HAS_GENRE-Movie-RATED-User`` 存在的必要前提）。
- 迭代二结果**不入图**（草案 §6.5 选项 A），只在 manifest 登记版本号。

来源字段（任务书 §3.2 六项）
---------------------------
``source_dataset_version`` / ``source_record_id`` / ``train_cutoff`` /
``created_by`` / ``artifact_version`` / ``source_rule_version``
派生结果另需 ``algo_name`` / ``algo_version`` / ``algo_params``。

存储形态
--------
迭代三不引入图数据库服务（不新增顶层目录、不提交大快照）：
    ``data/graphs/<graph_version>/staging|published`` 下是 **JSONL 三件套**
    （``nodes.jsonl`` / ``edges.jsonl`` / ``manifest.json``），
    由 ``store`` 提供加载与索引。这样图谱是"可 diff、可校验、可回查"的纯数据，
    与迭代一/二"工具 + 版本登记"的工程风格一致。
"""

GRAPH_SCHEMA_VERSION = 'graph-schema-v1'

NODE_TYPES = ('User', 'Movie', 'Genre')
RELATION_TYPES = ('RATED', 'HAS_GENRE')

# 关系端点约束（校验引用完整性时按此表断言）
RELATION_ENDPOINTS = {
    'RATED': ('User', 'Movie'),
    'HAS_GENRE': ('Movie', 'Genre'),
}

# 允许的关系方向：只允许正向；反向边视为 schema 违例
RELATION_DIRECTION = {
    'RATED': 'User->Movie',
    'HAS_GENRE': 'Movie->Genre',
}

# ---------------------------------------------------------------------------
# 节点/边字段（顺序即 JSONL 字段顺序，便于 diff）
# ---------------------------------------------------------------------------
NODE_COMMON_FIELDS = (
    'node_id',           # 形如 'User:1' / 'Movie:1196' / 'Genre:Sci-Fi'
    'node_type',         # NODE_TYPES 之一
    'key',               # 业务主键：user_id / movie_id / genre_name
    'artifact_version',  # == graph_version
    'source_dataset_version',
    'source_rule_version',
    'source_record_id',  # users.dat:1 / movies.dat:1196
    'train_cutoff',      # epoch，训练期截止（T1_epoch）
    'created_by',        # source_data / algorithm
)

USER_ATTRIBUTE_FIELDS = ('gender', 'age', 'occupation', 'zipcode')
MOVIE_ATTRIBUTE_FIELDS = ('title', 'year', 'genres')
GENRE_ATTRIBUTE_FIELDS = ()

NODE_ATTRIBUTE_FIELDS = {
    'User': USER_ATTRIBUTE_FIELDS,
    'Movie': MOVIE_ATTRIBUTE_FIELDS,
    'Genre': GENRE_ATTRIBUTE_FIELDS,
}

EDGE_FIELDS = (
    'edge_id',           # 'User:1|RATED|Movie:1196'
    'source_node',
    'relation',
    'target_node',
    'source_dataset_version',
    'source_rule_version',
    'source_record_id',  # ratings.dat:12345（原始文件行号）
    'train_cutoff',
    'created_by',
    'artifact_version',
    'attributes',        # RATED -> {rating, timestamp}；HAS_GENRE -> {}
)

CREATED_BY_VALUES = ('source_data', 'algorithm')

# 用户属性未核验：任务书 §3.1 要求保留"未经核验"的限制说明
USER_ATTR_CAVEAT = ('人口学属性（gender/age/occupation/zipcode）来自 MovieLens 数据集本身，'
                    '未经独立核验，仅可作为展示/分群参考，不得当作真实人口统计事实。')

# 评分合法域（与 hadoop/config/rules.json ratings.rating_min/max 对齐，运行时再校验一次）
RATING_MIN = 1
RATING_MAX = 5


# ---------------------------------------------------------------------------
# 词表：一律从 hadoop/config/rules.json 取，绝不本地硬编码 18 个类型名
# ---------------------------------------------------------------------------
def valid_genres(rules_cfg):
    """返回 rules.json 登记的类型词表（18 类，含带撇号的 Children's）。"""
    genres = (rules_cfg or {}).get('genres', {}).get('valid')
    if not genres:
        raise ValueError('rules.json 缺少 genres.valid，无法构建 Genre 词表')
    return list(genres)


def genre_node_id(genre_name):
    return 'Genre:%s' % genre_name


def user_node_id(user_id):
    return 'User:%d' % int(user_id)


def movie_node_id(movie_id):
    return 'Movie:%d' % int(movie_id)


def node_id_of(node_type, key):
    return {
        'User': user_node_id,
        'Movie': movie_node_id,
        'Genre': lambda k: genre_node_id(k),
    }[node_type](key)


def edge_id(source_node, relation, target_node):
    return '%s|%s|%s' % (source_node, relation, target_node)


# ---------------------------------------------------------------------------
# 字段字典（供 I3-02 交付物与文档生成）
# ---------------------------------------------------------------------------
def field_dictionary():
    """返回字段字典列表，直接可序列化成 I3-02 的交付表格。"""
    rows = [
        {'field': 'node_id', 'scope': 'node', 'type': 'string',
         'desc': '全局唯一节点标识，格式 <NodeType>:<key>',
         'required': True},
        {'field': 'node_type', 'scope': 'node', 'type': 'enum',
         'desc': '枚举 %s' % (list(NODE_TYPES),), 'required': True},
        {'field': 'key', 'scope': 'node', 'type': 'string|int',
         'desc': '业务主键：User.user_id / Movie.movie_id / Genre.genre_name',
         'required': True},
        {'field': 'source_dataset_version', 'scope': 'node,edge', 'type': 'string',
         'desc': '输入数据版本（rules.json output_version）', 'required': True},
        {'field': 'source_rule_version', 'scope': 'node,edge', 'type': 'string',
         'desc': '清洗规则版本（rules.json rule_version）', 'required': True},
        {'field': 'source_record_id', 'scope': 'node,edge', 'type': 'string',
         'desc': '可定位的原始记录键，如 ratings.dat:12345（1-based 行号）',
         'required': True},
        {'field': 'train_cutoff', 'scope': 'node,edge', 'type': 'int',
         'desc': '训练期截止 epoch（rules.json time.T1_epoch）', 'required': True},
        {'field': 'created_by', 'scope': 'node,edge', 'type': 'enum',
         'desc': '来源类型 %s；当前图谱全部为 source_data（迭代二结果不入图）'
                 % (list(CREATED_BY_VALUES),), 'required': True},
        {'field': 'artifact_version', 'scope': 'node,edge', 'type': 'string',
         'desc': '图谱版本（== graph_version）', 'required': True},
        {'field': 'algo_name', 'scope': 'node,edge', 'type': 'string',
         'desc': '仅 created_by=algorithm 时必填', 'required': False},
        {'field': 'algo_version', 'scope': 'node,edge', 'type': 'string',
         'desc': '仅 created_by=algorithm 时必填', 'required': False},
        {'field': 'algo_params', 'scope': 'node,edge', 'type': 'object',
         'desc': '仅 created_by=algorithm 时必填（参数摘要）', 'required': False},
    ]
    for ntype in NODE_TYPES:
        for f in NODE_ATTRIBUTE_FIELDS[ntype]:
            rows.append({'field': f, 'scope': 'node:%s' % ntype,
                         'type': 'string|int|list', 'desc': '%s 属性' % ntype,
                         'required': False})
    rows.append({'field': 'rating', 'scope': 'edge:RATED', 'type': 'int',
                 'desc': '评分值，域 [%d,%d]' % (RATING_MIN, RATING_MAX),
                 'required': True})
    rows.append({'field': 'timestamp', 'scope': 'edge:RATED', 'type': 'int',
                 'desc': '评分事件时间（epoch 秒），必须 <= train_cutoff',
                 'required': True})
    return rows


SCHEMA_NOTES = (
    '关系名统一为 HAS_GENRE；BELONGS_TO 是作业七的旧称，仅作别名记录，不写入图谱。',
    'Genre 必须是独立节点：Wide & Deep 用它作物品侧稀疏特征，KGAT 用它构造高阶路径。',
    'Movie.genres 保留为属性（多值列表）以便展示与基于内容的证据构造，与 HAS_GENRE 边双保存。',
    'RATED 只包含训练期（timestamp <= T1）记录；验证期/测试期评分不建边。',
    '迭代二（画像/聚类/降维）结果不入图，仅在图谱 manifest 登记版本号并在推荐服务运行时联查。',
    USER_ATTR_CAVEAT,
)
