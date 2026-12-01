#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared model, graph, version, and response helpers for recommendation tools."""

import collections
import math
import os
import random
import sys

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

_HERE = os.path.dirname(os.path.abspath(__file__))
_TOOLS_DIR = os.path.dirname(_HERE)
_SRC_DIR = os.path.join(os.path.dirname(_TOOLS_DIR), 'src')
for _path in (_SRC_DIR, _TOOLS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import config
from knowledge_graph import store
from knowledge_graph.artifacts import Iter2Sidecar
from knowledge_graph.errors import (
    ALGORITHM_FAILED,
    ALGORITHM_NOT_READY,
    GRAPH_NOT_READY,
    INSUFFICIENT_CANDIDATES,
    INVALID_PARAMETER,
    VERSION_MISMATCH,
    GraphError,
)
from knowledge_graph.query import GraphView, assert_enough_history, validate_evidence

ALGORITHM_VERSION = '1.0.0'
GENRE_LIMIT = 6
#: 训练期历史门槛的兜底值；实际取值以 analysis.json 的 min_train_ratings 为准
#: （与 profile-v1 口径一致）。这里只在调用方未传参数时使用。
_MIN_TRAIN_RATINGS_DEFAULT = 10


def _vocab(values):
    return {value: i for i, value in enumerate(sorted(set(values)), 1)}


def _user_group_map(view, sidecar):
    return {uid: sidecar.user_group(uid)[0] for uid in view.user_by_key}


def make_feature_data(view, groups):
    """Build deterministic categorical vocabularies and graph feature matrices."""
    user_ids = sorted(view.user_by_key)
    movie_ids = sorted(view.movie_by_key)
    genre_names = sorted(view.genre_by_key)
    group_vocab = _vocab(groups.values())
    gender_vocab = _vocab(str(view.user_by_key[u].get('gender') or 'UNKNOWN')
                          for u in user_ids)
    age_vocab = _vocab(str(view.user_by_key[u].get('age') or 'UNKNOWN')
                       for u in user_ids)
    occupation_vocab = _vocab(
        str(view.user_by_key[u].get('occupation') or 'UNKNOWN')
        for u in user_ids)
    genre_vocab = _vocab(genre_names)
    user_index = {uid: i for i, uid in enumerate(user_ids)}
    movie_index = {mid: i for i, mid in enumerate(movie_ids)}

    user_side = np.zeros((len(user_ids), 4), dtype=np.int64)
    for uid, index in user_index.items():
        user = view.user_by_key[uid]
        user_side[index] = (
            group_vocab[groups[uid]],
            gender_vocab[str(user.get('gender') or 'UNKNOWN')],
            age_vocab[str(user.get('age') or 'UNKNOWN')],
            occupation_vocab[str(user.get('occupation') or 'UNKNOWN')],
        )

    movie_genres = np.zeros((len(movie_ids) + 1, GENRE_LIMIT), dtype=np.int64)
    for mid, index in movie_index.items():
        for offset, genre in enumerate(sorted(view.genres_of(mid))[:GENRE_LIMIT]):
            movie_genres[index, offset] = genre_vocab[genre]

    return {
        'user_ids': user_ids,
        'movie_ids': movie_ids,
        'user_index': user_index,
        'movie_index': movie_index,
        'user_side': user_side,
        'movie_genres': movie_genres,
        'group_vocab': group_vocab,
        'gender_vocab': gender_vocab,
        'age_vocab': age_vocab,
        'occupation_vocab': occupation_vocab,
        'genre_vocab': genre_vocab,
    }


def model_vocab(feature_data):
    return {
        'user_ids': feature_data['user_ids'],
        'movie_ids': feature_data['movie_ids'],
        'group_vocab': feature_data['group_vocab'],
        'gender_vocab': feature_data['gender_vocab'],
        'age_vocab': feature_data['age_vocab'],
        'occupation_vocab': feature_data['occupation_vocab'],
        'genre_vocab': feature_data['genre_vocab'],
    }


class WideDeepModel(nn.Module):
    """Wide linear crosses plus a deep embedding/MLP ranking component."""

    def __init__(self, feature_data, embedding_dim=16,
                 hidden_dims=(64, 32), dropout=0.1):
        super(WideDeepModel, self).__init__()
        self.n_users = len(feature_data['user_ids'])
        self.n_movies = len(feature_data['movie_ids'])
        self.n_groups = len(feature_data['group_vocab'])
        self.n_genders = len(feature_data['gender_vocab'])
        self.n_ages = len(feature_data['age_vocab'])
        self.n_occupations = len(feature_data['occupation_vocab'])
        self.n_genres = len(feature_data['genre_vocab'])
        self.embedding_dim = int(embedding_dim)
        self.register_buffer(
            'movie_genres', torch.as_tensor(feature_data['movie_genres']))

        self.user_embedding = nn.Embedding(self.n_users, embedding_dim)
        self.movie_embedding = nn.Embedding(self.n_movies, embedding_dim)
        self.group_embedding = nn.Embedding(self.n_groups + 1, embedding_dim,
                                            padding_idx=0)
        self.gender_embedding = nn.Embedding(self.n_genders + 1, embedding_dim,
                                             padding_idx=0)
        self.age_embedding = nn.Embedding(self.n_ages + 1, embedding_dim,
                                          padding_idx=0)
        self.occupation_embedding = nn.Embedding(
            self.n_occupations + 1, embedding_dim, padding_idx=0)
        self.genre_embedding = nn.Embedding(self.n_genres + 1, embedding_dim,
                                            padding_idx=0)

        layers = []
        width = embedding_dim * 7
        for hidden in hidden_dims:
            layers.extend((nn.Linear(width, int(hidden)), nn.ReLU(),
                           nn.Dropout(float(dropout))))
            width = int(hidden)
        layers.append(nn.Linear(width, 1))
        self.deep = nn.Sequential(*layers)

        self.wide_user = nn.Embedding(self.n_users, 1)
        self.wide_movie = nn.Embedding(self.n_movies, 1)
        self.wide_group = nn.Embedding(self.n_groups + 1, 1, padding_idx=0)
        self.wide_gender = nn.Embedding(self.n_genders + 1, 1, padding_idx=0)
        self.wide_age = nn.Embedding(self.n_ages + 1, 1, padding_idx=0)
        self.wide_occupation = nn.Embedding(self.n_occupations + 1, 1,
                                            padding_idx=0)
        self.wide_genre = nn.Embedding(self.n_genres + 1, 1, padding_idx=0)
        genre_cardinality = self.n_genres + 1
        self.wide_group_genre = nn.Embedding(
            (self.n_groups + 1) * genre_cardinality, 1)
        self.wide_occupation_genre = nn.Embedding(
            (self.n_occupations + 1) * genre_cardinality, 1)
        self.wide_bias = nn.Parameter(torch.zeros(1))

    def forward(self, user_ids, movie_ids, user_side, movie_genres):
        user_embedding = self.user_embedding(user_ids)
        movie_embedding = self.movie_embedding(movie_ids)
        group, gender, age, occupation = user_side.unbind(dim=1)
        group_embedding = self.group_embedding(group)
        gender_embedding = self.gender_embedding(gender)
        age_embedding = self.age_embedding(age)
        occupation_embedding = self.occupation_embedding(occupation)
        genre_embeddings = self.genre_embedding(movie_genres)
        mask = movie_genres.ne(0).unsqueeze(-1)
        genre_sum = (genre_embeddings * mask).sum(dim=1)
        genre_count = mask.sum(dim=1).clamp(min=1)
        genre_embedding = genre_sum / genre_count

        deep_input = torch.cat((
            user_embedding, group_embedding, gender_embedding, age_embedding,
            occupation_embedding, movie_embedding, genre_embedding), dim=1)
        logits = self.deep(deep_input).squeeze(1)

        wide = (self.wide_user(user_ids).squeeze(1)
                + self.wide_movie(movie_ids).squeeze(1)
                + self.wide_group(group).squeeze(1)
                + self.wide_gender(gender).squeeze(1)
                + self.wide_age(age).squeeze(1)
                + self.wide_occupation(occupation).squeeze(1)
                + self.wide_bias)
        genre_mask = movie_genres.ne(0)
        group_cross = group.unsqueeze(1) * (self.n_genres + 1) + movie_genres
        occupation_cross = (occupation.unsqueeze(1) * (self.n_genres + 1)
                            + movie_genres)
        group_cross_values = self.wide_group_genre(group_cross).squeeze(-1)
        occupation_cross_values = self.wide_occupation_genre(
            occupation_cross).squeeze(-1)
        wide = wide + ((self.wide_genre(movie_genres).squeeze(-1)
                        + group_cross_values + occupation_cross_values)
                       * genre_mask).sum(dim=1) / genre_mask.sum(
                           dim=1).clamp(min=1)
        return logits + wide


class KGATModel(nn.Module):
    """Relation-aware two-hop propagation: User <- RATED - Movie - HAS_GENRE -> Genre."""

    def __init__(self, feature_data, histories, embedding_dim=32,
                 dropout=0.1):
        super(KGATModel, self).__init__()
        self.n_users = len(feature_data['user_ids'])
        self.n_movies = len(feature_data['movie_ids'])
        self.n_genres = len(feature_data['genre_vocab'])
        self.embedding_dim = int(embedding_dim)
        self.dropout = float(dropout)
        self.register_buffer(
            'movie_genres', torch.as_tensor(feature_data['movie_genres']))
        self.register_buffer('histories', torch.as_tensor(histories))
        self.user_embedding = nn.Embedding(self.n_users, embedding_dim)
        self.movie_embedding = nn.Embedding(self.n_movies + 1, embedding_dim,
                                             padding_idx=self.n_movies)
        self.genre_embedding = nn.Embedding(self.n_genres + 1, embedding_dim,
                                            padding_idx=0)
        self.relation_embedding = nn.Embedding(2, embedding_dim)
        self.movie_query = nn.Linear(embedding_dim, embedding_dim, bias=False)
        self.genre_key = nn.Linear(embedding_dim, embedding_dim, bias=False)
        self.genre_value = nn.Linear(embedding_dim, embedding_dim, bias=False)
        self.user_query = nn.Linear(embedding_dim, embedding_dim, bias=False)
        self.rated_key = nn.Linear(embedding_dim, embedding_dim, bias=False)

    def _movie_representation(self, movie_ids):
        movie = self.movie_embedding(movie_ids)
        genre_ids = self.movie_genres[movie_ids]
        genres = self.genre_embedding(genre_ids)
        mask = genre_ids.ne(0)
        query = self.movie_query(movie).unsqueeze(-2)
        relation = self.relation_embedding.weight[1]
        logits = ((query * self.genre_key(genres + relation)).sum(dim=-1)
                  / math.sqrt(self.embedding_dim))
        logits = logits.masked_fill(~mask, -1.0e9)
        attention = torch.softmax(logits, dim=-1) * mask
        attention = attention / attention.sum(dim=-1, keepdim=True).clamp(min=1e-8)
        context = (attention.unsqueeze(-1) * self.genre_value(genres)).sum(dim=-2)
        return movie + F.dropout(context, self.dropout, training=self.training)

    def representations(self, user_ids, histories):
        user = self.user_embedding(user_ids)
        history_items = self._movie_representation(histories)
        mask = histories.ne(self.n_movies)
        relation = self.relation_embedding.weight[0]
        query = self.user_query(user).unsqueeze(1)
        logits = ((query * self.rated_key(history_items + relation)).sum(dim=-1)
                  / math.sqrt(self.embedding_dim))
        logits = logits.masked_fill(~mask, -1.0e9)
        attention = torch.softmax(logits, dim=1) * mask
        attention = attention / attention.sum(dim=1, keepdim=True).clamp(min=1e-8)
        context = (attention.unsqueeze(-1) * history_items).sum(dim=1)
        return user + F.dropout(context, self.dropout, training=self.training)

    def forward(self, user_ids, movie_ids, histories):
        user = self.representations(user_ids, histories)
        movie = self._movie_representation(movie_ids)
        return (user * movie).sum(dim=-1)


def load_sidecar(repo_dir, versions_cfg, profile_version=None):
    return Iter2Sidecar(repo_dir, versions_cfg, profile_version=profile_version)


def checkpoint_metadata(sidecar):
    description = sidecar.describe()
    return {
        'profile_version': description['profile_version'],
        'cluster_version': description['cluster_version'],
        'T1_epoch': description['T1_epoch'],
    }


def _algorithm_entry(acfg, algorithm):
    entry = ((acfg.get('algorithms') or {}).get('recommendation') or {}).get(
        algorithm)
    if not isinstance(entry, dict) or not entry.get('module'):
        raise GraphError(ALGORITHM_NOT_READY,
                         '推荐算法 %s 未在 analysis.json 登记' % algorithm,
                         {'algorithm': algorithm})
    return entry


def _parameters(entry, supplied):
    defaults = dict(entry.get('parameters') or {})
    supplied = supplied or {}
    if not isinstance(supplied, dict):
        raise GraphError(INVALID_PARAMETER, 'parameters 必须是 JSON object')
    allowed = entry.get('allowed_parameters') or {}
    for key, value in supplied.items():
        if key not in allowed:
            raise GraphError(INVALID_PARAMETER, '不支持参数 %r' % key,
                             {'allowed': sorted(allowed)})
        bounds = allowed[key]
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not bounds[0] <= value <= bounds[1]):
            raise GraphError(INVALID_PARAMETER,
                             '参数 %s 必须在 [%s, %s] 范围内'
                             % (key, bounds[0], bounds[1]),
                             {'parameter': key, 'value': value})
        if isinstance(defaults.get(key), int):
            if not isinstance(value, int):
                raise GraphError(INVALID_PARAMETER,
                                 '参数 %s 必须是整数' % key,
                                 {'parameter': key, 'value': value})
            value = int(value)
        defaults[key] = value
    return defaults


def _load_graph_context(payload, algorithm, acfg, rcfg):
    repo_dir = config.REPO_DIR
    versions_cfg = config.load_versions_registry()
    graph_version = payload.get('graph_version')
    graph = store.load_graph(repo_dir, graph_version,
                             versions_path=config.VERSIONS_PATH)
    view = GraphView(graph)
    entry = _algorithm_entry(acfg, algorithm)
    checkpoint_path = config.resolve_repo_path(entry['artifact'])
    if not os.path.isfile(checkpoint_path):
        raise GraphError(ALGORITHM_NOT_READY,
                         '算法检查点尚未训练: %s' % checkpoint_path,
                         {'algorithm': algorithm,
                          'hint': '运行 agent/tools/recommendation/train_recommenders.py'})
    try:
        checkpoint = torch.load(checkpoint_path, map_location='cpu',
                                weights_only=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise GraphError(ALGORITHM_NOT_READY,
                         '无法加载推荐模型检查点: %s' % exc,
                         {'checkpoint': checkpoint_path})
    if checkpoint.get('algorithm') != algorithm:
        raise GraphError(VERSION_MISMATCH,
                         '检查点算法名与请求不匹配',
                         {'requested': algorithm,
                          'checkpoint': checkpoint.get('algorithm')})
    if checkpoint.get('algorithm_version') != entry.get(
            'algorithm_version', ALGORITHM_VERSION):
        raise GraphError(VERSION_MISMATCH, '算法检查点版本与配置不一致',
                         {'checkpoint_version': checkpoint.get(
                             'algorithm_version'),
                          'configured_version': entry.get(
                              'algorithm_version', ALGORITHM_VERSION)})
    if checkpoint.get('graph_version') != graph['graph_version']:
        raise GraphError(VERSION_MISMATCH,
                         '模型检查点绑定图谱 %s，请求图谱为 %s'
                         % (checkpoint.get('graph_version'),
                            graph['graph_version']),
                         {'checkpoint_graph_version':
                          checkpoint.get('graph_version'),
                          'requested_graph_version': graph['graph_version']})
    sidecar = load_sidecar(repo_dir, versions_cfg,
                           checkpoint.get('profile_version'))
    sidecar_version = checkpoint_metadata(sidecar)
    if sidecar_version != checkpoint.get('iteration2_versions'):
        raise GraphError(VERSION_MISMATCH,
                         '画像/聚类侧车版本与模型检查点不一致',
                         {'checkpoint_versions':
                          checkpoint.get('iteration2_versions'),
                          'current_versions': sidecar_version})
    groups = _user_group_map(view, sidecar)
    feature_data = make_feature_data(view, groups)
    if model_vocab(feature_data) != checkpoint.get('vocab'):
        raise GraphError(VERSION_MISMATCH,
                         '当前图谱特征字典与模型检查点不一致')
    return graph, view, sidecar, feature_data, checkpoint, entry


def _candidate_ids(view, payload, user_id, top_k):
    rated = set(view.rated_movie_ids(user_id))
    excluded = set()
    raw_excluded = payload.get('exclude_movie_ids') or []
    if not isinstance(raw_excluded, list):
        raise GraphError(INVALID_PARAMETER,
                         'exclude_movie_ids 必须是整数数组')
    for movie_id in raw_excluded:
        try:
            movie_id = int(movie_id)
        except (TypeError, ValueError):
            raise GraphError(INVALID_PARAMETER,
                             'exclude_movie_ids 只能包含整数电影 ID')
        view.movie(movie_id)
        excluded.add(movie_id)
    candidates = [mid for mid in view.all_movie_ids()
                  if mid not in rated and mid not in excluded]
    return candidates, top_k


def _load_model(algorithm, feature_data, checkpoint):
    params = checkpoint['parameters']
    if algorithm == 'wide_deep':
        model = WideDeepModel(
            feature_data,
            embedding_dim=params['embedding_dim'],
            hidden_dims=tuple(params['hidden_dims']),
            dropout=params['dropout'])
    elif algorithm == 'kgat':
        model = KGATModel(
            feature_data,
            checkpoint['histories'],
            embedding_dim=params['embedding_dim'],
            dropout=params['dropout'])
    else:
        raise GraphError(ALGORITHM_NOT_READY, '未知推荐算法: %s' % algorithm)
    try:
        model.load_state_dict(checkpoint['model_state'])
    except (KeyError, RuntimeError) as exc:
        raise GraphError(ALGORITHM_NOT_READY,
                         '模型参数与算法结构不兼容: %s' % exc)
    model.eval()
    return model


def _score_wide_deep(model, feature_data, user_id, candidate_ids):
    user_index = feature_data['user_index'][user_id]
    device_user = torch.full((len(candidate_ids),), user_index,
                             dtype=torch.long)
    movie_indices = torch.as_tensor(
        [feature_data['movie_index'][mid] for mid in candidate_ids],
        dtype=torch.long)
    user_side = torch.as_tensor(
        np.repeat(feature_data['user_side'][user_index:user_index + 1],
                  len(candidate_ids), axis=0), dtype=torch.long)
    genres = torch.as_tensor(
        feature_data['movie_genres'][movie_indices.numpy()], dtype=torch.long)
    with torch.no_grad():
        scores = model(device_user, movie_indices, user_side, genres)
    return scores.cpu().numpy().tolist()


def _history_matrix(view, feature_data, history_size):
    n_movies = len(feature_data['movie_ids'])
    histories = np.full((len(feature_data['user_ids']), history_size),
                        n_movies, dtype=np.int64)
    for uid, user_index in feature_data['user_index'].items():
        rows = view.user_rated.get(uid, [])
        rows = sorted(rows,
                      key=lambda pair: pair[1]['attributes']['timestamp'],
                      reverse=True)[:history_size]
        for offset, (movie, _edge) in enumerate(rows):
            histories[user_index, offset] = feature_data['movie_index'][
                int(movie['key'])]
    return histories


def validation_relevance(clean_dir, view, t1_epoch, t2_epoch):
    """Read only T1 < timestamp <= T2 records as held-out relevant items."""
    path = os.path.join(clean_dir, 'ratings.dat')
    if not os.path.isfile(path):
        raise GraphError(ALGORITHM_NOT_READY,
                         '无法评估：验证期评分文件不存在: %s' % path)
    relevant = collections.defaultdict(set)
    with open(path, 'rb') as source:
        for line_number, line in enumerate(source, 1):
            fields = line.rstrip(b'\r\n').split(b'::')
            if len(fields) != 4:
                raise GraphError(ALGORITHM_FAILED,
                                 'ratings.dat 第 %d 行字段数不为 4'
                                 % line_number)
            try:
                user_id, movie_id, rating, timestamp = map(int, fields)
            except ValueError:
                raise GraphError(ALGORITHM_FAILED,
                                 'ratings.dat 第 %d 行存在非整数'
                                 % line_number)
            if t1_epoch < timestamp <= t2_epoch and rating >= 4:
                if user_id in view.user_by_key and movie_id in view.movie_by_key:
                    relevant[user_id].add(movie_id)
    return relevant


def _evidence_supported_movie_ids(view, user_id, candidate_ids):
    """Return candidates connected to a high-rated training movie by genre."""
    liked_genres = set()
    for movie, _edge in view.high_rated(user_id):
        liked_genres.update(view.genres_of(int(movie['key'])))
    if not liked_genres:
        return []
    return [movie_id for movie_id in candidate_ids
            if liked_genres.intersection(view.genres_of(movie_id))]


def _top_movie_ids(candidate_ids, scores, top_k):
    """Rank deterministically by descending raw score, then movie ID."""
    if not candidate_ids:
        return []
    score_array = np.asarray(scores, dtype=np.float64)
    movie_array = np.asarray(candidate_ids, dtype=np.int64)
    order = np.lexsort((movie_array, -score_array))
    return [candidate_ids[int(index)] for index in order[:top_k]]


def _ranking_metrics(top_movies, relevant, candidate_count):
    hits = 0
    dcg = 0.0
    for rank, movie_id in enumerate(top_movies, 1):
        if movie_id in relevant:
            hits += 1
            dcg += 1.0 / math.log2(rank + 1)
    ideal_hits = min(len(relevant), candidate_count, 10)
    ideal_dcg = sum(1.0 / math.log2(rank + 1)
                    for rank in range(1, ideal_hits + 1))
    return (hits / float(len(relevant)),
            dcg / ideal_dcg if ideal_dcg else 0.0)


def _sigmoid(value):
    if value >= 0:
        return 1.0 / (1.0 + math.exp(-value))
    exp_value = math.exp(value)
    return exp_value / (1.0 + exp_value)


def evaluate_model(algorithm, model, view, feature_data, relevant,
                   parameters):
    """Compare full-catalog ranking with the evidence-filtered serving pool."""
    recall_values = []
    ndcg_values = []
    serving_recall_values = []
    serving_ndcg_values = []
    candidate_score_stds = []
    serving_score_stds = []
    recommended_genres = set()
    serving_genres = set()
    popularity = {mid: len(view.movie_rated.get(mid, []))
                  for mid in feature_data['movie_ids']}
    popularity_order = sorted(popularity,
                              key=lambda mid: (popularity[mid], mid))
    popularity_rank = {mid: rank / max(len(popularity_order) - 1, 1)
                       for rank, mid in enumerate(popularity_order)}
    evidence_supported = 0
    evaluated_recommendations = 0
    evaluated_positives = 0
    popularity_percentile_sum = 0.0
    serving_popularity_sum = 0.0
    total_candidates = 0
    total_supported_candidates = 0
    total_relevant_supported = 0
    serving_users = 0
    score_count = 0
    saturated_probability_count = 0
    score_min = None
    score_max = None
    k = 10
    for user_id in sorted(relevant):
        if (user_id not in view.user_by_key
                or len(view.user_rated.get(user_id, []))
                < int(parameters.get('min_train_ratings', 10))):
            continue
        seen = set(view.rated_movie_ids(user_id))
        positives = relevant[user_id] - seen
        if not positives:
            continue
        candidates = [mid for mid in feature_data['movie_ids']
                      if mid not in seen]
        if not candidates:
            continue
        supported = _evidence_supported_movie_ids(view, user_id, candidates)
        supported_set = set(supported)
        total_candidates += len(candidates)
        total_supported_candidates += len(supported)
        total_relevant_supported += len(positives & supported_set)
        scorer = _score_wide_deep if algorithm == 'wide_deep' else _score_kgat
        scores = np.asarray(scorer(model, feature_data, user_id, candidates))
        candidate_score_stds.append(float(scores.std()))
        score_count += int(scores.size)
        if scores.size:
            local_min = float(scores.min())
            local_max = float(scores.max())
            score_min = local_min if score_min is None else min(score_min, local_min)
            score_max = local_max if score_max is None else max(score_max, local_max)
            saturated_probability_count += int(np.count_nonzero(
                np.where(scores >= 0,
                         1.0 / (1.0 + np.exp(-np.clip(scores, -80, 80))),
                         np.exp(np.clip(scores, -80, 80))
                         / (1.0 + np.exp(np.clip(scores, -80, 80))))
                >= 0.99999))
        score_by_movie = dict(zip(candidates, scores.tolist()))
        top_movies = _top_movie_ids(candidates, scores, k)
        recall, ndcg = _ranking_metrics(top_movies, positives, len(candidates))
        recall_values.append(recall)
        ndcg_values.append(ndcg)
        for rank, movie_id in enumerate(top_movies, 1):
            recommended_genres.update(view.genres_of(movie_id))
            evaluated_recommendations += 1
            popularity_percentile_sum += popularity_rank[movie_id]
            evidence_supported += int(movie_id in supported_set)

        supported_scores = [score_by_movie[mid] for mid in supported]
        if supported_scores:
            serving_score_stds.append(float(np.std(supported_scores)))
        serving_top = _top_movie_ids(supported, supported_scores, k)
        if len(supported) >= k:
            serving_recall, serving_ndcg = _ranking_metrics(
                serving_top, positives, len(candidates))
            serving_recall_values.append(serving_recall)
            serving_ndcg_values.append(serving_ndcg)
            serving_users += 1
            for movie_id in serving_top:
                serving_genres.update(view.genres_of(movie_id))
                serving_popularity_sum += popularity_rank[movie_id]
        evaluated_positives += len(positives)
    if not recall_values:
        raise GraphError(ALGORITHM_FAILED,
                         '验证期没有满足历史阈值的相关用户/电影')
    return {
        'recall_at_10': float(np.mean(recall_values)),
        'ndcg_at_10': float(np.mean(ndcg_values)),
        'evaluated_users': len(recall_values),
        'relevant_items': evaluated_positives,
        'genre_catalog_coverage': (len(recommended_genres)
                                   / float(max(len(view.genre_by_key), 1))),
        'genres_recommended': sorted(recommended_genres),
        'evidence_coverage_at_10': (
            evidence_supported / float(max(evaluated_recommendations, 1))),
        'mean_train_popularity_percentile_at_10': (
            popularity_percentile_sum / evaluated_recommendations
            if evaluated_recommendations else 0.0),
        'evidence_candidate_coverage': (
            total_supported_candidates / float(max(total_candidates, 1))),
        'evidence_relevant_item_coverage': (
            total_relevant_supported / float(max(evaluated_positives, 1))),
        'mean_evidence_supported_candidates': (
            total_supported_candidates / float(max(len(recall_values), 1))),
        'serving_evaluated_users': serving_users,
        'serving_success_rate': (
            serving_users / float(max(len(recall_values), 1))),
        'serving_recall_at_10': (
            float(np.mean(serving_recall_values))
            if serving_recall_values else 0.0),
        'serving_ndcg_at_10': (
            float(np.mean(serving_ndcg_values))
            if serving_ndcg_values else 0.0),
        'serving_genre_catalog_coverage': (
            len(serving_genres) / float(max(len(view.genre_by_key), 1))),
        'serving_mean_train_popularity_percentile_at_10': (
            serving_popularity_sum / float(max(serving_users * k, 1))),
        'mean_candidate_score_std': (
            float(np.mean(candidate_score_stds)) if candidate_score_stds else 0.0),
        'mean_serving_candidate_score_std': (
            float(np.mean(serving_score_stds)) if serving_score_stds else 0.0),
        'raw_score_min': score_min,
        'raw_score_max': score_max,
        'score_probability_saturation_rate': (
            saturated_probability_count / float(max(score_count, 1))),
    }


def _score_kgat(model, feature_data, user_id, candidate_ids):
    user_index = feature_data['user_index'][user_id]
    movie_indices = torch.as_tensor(
        [feature_data['movie_index'][mid] for mid in candidate_ids],
        dtype=torch.long)
    with torch.no_grad():
        user = model.representations(
            torch.as_tensor([user_index], dtype=torch.long),
            model.histories[user_index].unsqueeze(0))
        movie = model._movie_representation(movie_indices)
        scores = (user * movie).sum(dim=-1)
    return scores.cpu().numpy().tolist()


def recommend(payload, algorithm, acfg=None, rcfg=None):
    acfg = acfg or config.load_analysis()
    rcfg = rcfg or config.load_rules()
    if not isinstance(payload, dict):
        raise GraphError(INVALID_PARAMETER, '请求必须是 JSON object')
    requested_algorithm = payload.get('algorithm')
    if requested_algorithm not in (None, '', algorithm):
        raise GraphError(INVALID_PARAMETER,
                         '工具 %s 不接受 algorithm=%s'
                         % (algorithm, requested_algorithm),
                         {'tool_algorithm': algorithm,
                          'requested_algorithm': requested_algorithm})
    entry = _algorithm_entry(acfg, algorithm)
    parameters = _parameters(entry, payload.get('parameters'))
    if isinstance(payload.get('user_id'), bool):
        raise GraphError(INVALID_PARAMETER, 'user_id 必须是整数')
    try:
        user_id = int(payload['user_id'])
    except (KeyError, TypeError, ValueError):
        raise GraphError(INVALID_PARAMETER, 'user_id 必须是整数')
    raw_top_k = payload.get('top_k', 10)
    if isinstance(raw_top_k, bool) or not isinstance(raw_top_k, int):
        raise GraphError(INVALID_PARAMETER, 'top_k 必须是整数')
    top_k = raw_top_k
    if not 1 <= top_k <= 100:
        raise GraphError(INVALID_PARAMETER, 'top_k 必须在 [1, 100] 范围内')

    graph, view, sidecar, feature_data, checkpoint, _entry = (
        _load_graph_context(payload, algorithm, acfg, rcfg))
    view.user(user_id)
    min_history = int(parameters.get('min_train_ratings', 10))
    assert_enough_history(view, user_id, min_history)
    candidate_ids, _ = _candidate_ids(view, payload, user_id, top_k)
    if len(candidate_ids) < top_k:
        raise GraphError(INSUFFICIENT_CANDIDATES,
                         '排除已评分和请求排除项后仅有 %d 个候选，少于 top_k=%d'
                         % (len(candidate_ids), top_k),
                         {'candidate_count': len(candidate_ids),
                          'top_k': top_k})

    model = _load_model(algorithm, feature_data, checkpoint)
    scorer = _score_wide_deep if algorithm == 'wide_deep' else _score_kgat
    scores = scorer(model, feature_data, user_id, candidate_ids)
    supported = _evidence_supported_movie_ids(view, user_id, candidate_ids)
    if len(supported) < top_k:
        raise GraphError(INSUFFICIENT_CANDIDATES,
                         '可由训练期图谱路径提供证据的候选仅 %d 个，少于 top_k=%d'
                         % (len(supported), top_k),
                         {'candidate_count': len(candidate_ids),
                          'evidence_supported_candidates': len(supported),
                          'top_k': top_k})
    evidence_by_movie = {}
    for movie_id in supported:
        if algorithm == 'wide_deep':
            evidence = view.genre_match_evidence(
                user_id, movie_id, max_items=parameters.get('max_evidence', 3))
        else:
            evidence = view.two_hop_paths(
                user_id, movie_id, max_paths=parameters.get('max_evidence', 3))
        if evidence:
            evidence_by_movie[movie_id] = evidence
    if len(evidence_by_movie) < top_k:
        raise GraphError(INSUFFICIENT_CANDIDATES,
                         '可构造完整证据的候选仅 %d 个，少于 top_k=%d'
                         % (len(evidence_by_movie), top_k),
                         {'evidence_supported_candidates':
                          len(evidence_by_movie),
                          'top_k': top_k})

    score_by_movie = dict(zip(candidate_ids, scores))
    ranked = _top_movie_ids(
        list(evidence_by_movie), [score_by_movie[mid]
                                  for mid in evidence_by_movie], top_k)
    recommendations = []
    for rank, movie_id in enumerate(ranked[:top_k], 1):
        movie = view.movie_by_key[movie_id]
        evidence = evidence_by_movie[movie_id]
        bad = validate_evidence(evidence)
        if bad:
            raise GraphError(ALGORITHM_FAILED,
                             '推荐证据缺少接口必填字段',
                             {'movie_id': movie_id, 'invalid_evidence': bad})
        recommendations.append({
            'rank': rank,
            'movie_id': str(movie_id),
            'title': movie.get('title'),
            'score': float(score_by_movie[movie_id]),
            'score_probability': _sigmoid(score_by_movie[movie_id]),
            'algorithm': algorithm,
            'algorithm_version': checkpoint['algorithm_version'],
            'parameters': parameters,
            'graph_version': graph['graph_version'],
            'evidence': evidence,
        })

    group, group_source = sidecar.user_group(user_id)
    limitations = [
        'score 是模型原始 logit 并用于排序；score_probability 是 sigmoid 变换，'
        '受负采样比例影响且未经概率校准，不代表用户真实点击概率。',
        '跨算法 raw logit 尺度不可直接比较。',
        '人口学属性未经独立核验，仅用于模型特征，不代表真实人口统计事实。',
    ]
    if group_source.startswith('kmeans_fallback'):
        limitations.append('user_group 未独立登记，使用迭代二 K-Means 指派: %s'
                           % group_source)
    result = {
        'user_id': str(user_id),
        'user_group': group,
        'recommendations': recommendations,
        'score_semantics': {
            'score': 'raw model logit; used for ranking within this algorithm',
            'score_probability': 'sigmoid(score), uncalibrated',
        },
        'limitations': limitations,
    }
    # 统一信封：与迭代二/图挖掘同一套必需键（analysis_runner.run_task 会
    # 逐项校验，缺任何一项即判"工具违约"拒收）。推荐额外给出 model_version
    # 与 result_version，使"这一条推荐由哪个模型、哪次运行产生"可追溯。
    recommendation_ids = [r['movie_id'] for r in recommendations]
    model_version = _model_version(checkpoint, algorithm)
    recommendation_created_at = _utc_now()
    return {
        'task_id': payload.get('task_id'),
        'status': 'SUCCESS',
        'task_type': 'recommendation',
        'algorithm': algorithm,
        'algorithm_tool': 'recommendation_%s' % algorithm,
        'algorithm_version': checkpoint['algorithm_version'],
        'model_version': model_version,
        'result_version': _result_version(algorithm, model_version,
                                          user_id, recommendation_ids,
                                          checkpoint['graph_version']),
        'parameters': parameters,
        'graph_version': graph['graph_version'],
        'projection_version': None,
        'data_version': graph['manifest'].get('dataset_version'),
        'profile_version': (checkpoint.get('iteration2_versions') or {}
                            ).get('profile_version'),
        'T1': graph['manifest'].get('T1'),
        'T2': graph['manifest'].get('T2'),
        'T1_epoch': graph['manifest'].get('T1_epoch'),
        'T2_epoch': graph['manifest'].get('T2_epoch'),
        'train_only': True,
        'code_version': _code_version(),
        'created_at': recommendation_created_at,
        'limitations': limitations,
        'result': result,
        'error': None,
    }


def _utc_now():
    """当前 UTC 时间（ISO8601，秒级）；信封 created_at 用。"""
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ')


def _model_version(checkpoint, algorithm):
    """模型版本：由检查点的算法名与其特征词表指纹派生。

    为什么不用文件 mtime/md5：模型是在推理时被加载的，取文件哈希每次都要
    读 3MB 且不稳定；词表与超参数才是"这个模型长什么样"的实质。
    同一份训练产物在任意机器上都得到同一 model_version。
    """
    import hashlib
    import json as _json
    core = _json.dumps({'algorithm': algorithm,
                        'algorithm_version': checkpoint.get('algorithm_version'),
                        'vocab': checkpoint.get('vocab'),
                        'parameters': checkpoint.get('parameters')},
                       ensure_ascii=False, sort_keys=True, default=str)
    return 'rm-%s' % hashlib.sha256(core.encode('utf-8')).hexdigest()[:10]


def _result_version(algorithm, model_version, user_id, movie_ids,
                    graph_version):
    """结果版本：同一模型 + 同一用户 + 同一图谱 + 同一输出 -> 同一 rv。

    让"这条推荐是哪次运行产生的"可核验：重跑同样的请求得到同样的 rv，
    改变图谱或输出顺序则 rv 变化。
    """
    import hashlib
    import json as _json
    core = _json.dumps({'algorithm': algorithm, 'model': model_version,
                        'graph': graph_version, 'user_id': str(user_id),
                        'movies': list(movie_ids)},
                       ensure_ascii=False, sort_keys=True)
    return 'rres-%s' % hashlib.sha256(core.encode('utf-8')).hexdigest()[:12]


def _code_version():
    """当前代码 commit（读不到时返回 None，不编造）。"""
    try:
        import subprocess
        repo = config.REPO_DIR
        out = subprocess.run(['git', '-C', repo, 'rev-parse', '--short', 'HEAD'],
                             capture_output=True, text=True, timeout=5)
        if out.returncode == 0:
            return out.stdout.strip() or None
    except Exception:
        pass
    return None


def _eligible_training_users(view, parameters):
    """训练期评分数达到 min_train_ratings 的用户集合。

    与 serving 侧的 assert_enough_history 同一口径：历史不足的用户
    在推荐服务里一律 INSUFFICIENT_HISTORY，不能为用户产生任何推荐。
    他们因此也不应作为**正样本**进入训练——否则模型会去拟合一批
    永远不会被服务的用户，既浪费容量，也让 n_positive 之类的
    训练统计与实际可服务的用户群不符。
    """
    threshold = int((parameters or {}).get(
        'min_train_ratings', _MIN_TRAIN_RATINGS_DEFAULT))
    return {uid for uid, rows in view.user_rated.items()
            if len(rows) >= threshold}


def _rating_rows(graph_view, eligible_users=None):
    """Yield training positives and the complete seen matrix from RATED edges."""
    user_index = {uid: i for i, uid in enumerate(sorted(graph_view.user_by_key))}
    movie_ids = sorted(graph_view.movie_by_key)
    movie_index = {mid: i for i, mid in enumerate(movie_ids)}
    seen = np.zeros((len(user_index), len(movie_index)), dtype=np.bool_)
    positives = []
    for uid, rows in graph_view.user_rated.items():
        if eligible_users is not None and uid not in eligible_users:
            continue
        uidx = user_index[uid]
        for movie, edge in rows:
            mid = int(movie['key'])
            midx = movie_index[mid]
            seen[uidx, midx] = True
            if int(edge['attributes']['rating']) >= 4:
                positives.append((uidx, midx))
    return user_index, movie_index, seen, np.asarray(positives, dtype=np.int64)


def _negative_samples(positive_users, seen, rng):
    if seen.shape[1] == 0:
        raise GraphError(INSUFFICIENT_CANDIDATES,
                         '训练图没有电影候选，无法采样负例')
    if seen[positive_users].all(axis=1).any():
        raise GraphError(INSUFFICIENT_CANDIDATES,
                         '存在已评分全部电影的用户，无法构造负样本')
    negatives = rng.integers(0, seen.shape[1], size=len(positive_users))
    collisions = seen[positive_users, negatives]
    while collisions.any():
        negatives[collisions] = rng.integers(
            0, seen.shape[1], size=int(collisions.sum()))
        collisions = seen[positive_users, negatives]
    return negatives


def train_wide_deep(view, feature_data, parameters):
    seed = int(parameters['seed'])
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    positives = []
    seen = np.zeros((len(feature_data['user_ids']),
                     len(feature_data['movie_ids'])), dtype=np.bool_)
    # 只把"可被服务"的用户作为训练正样本：见 _eligible_training_users
    eligible = _eligible_training_users(view, parameters)
    for uid, rows in view.user_rated.items():
        if uid not in eligible:
            continue
        uidx = feature_data['user_index'][uid]
        for movie, edge in rows:
            midx = feature_data['movie_index'][int(movie['key'])]
            seen[uidx, midx] = True
            if int(edge['attributes']['rating']) >= 4:
                positives.append((uidx, midx))
    if not positives:
        raise GraphError(ALGORITHM_NOT_READY,
                         '训练图中没有 rating >= 4 的正反馈边')
    positive = np.asarray(positives, dtype=np.int64)
    can_sample = ~seen[positive[:, 0]].all(axis=1)
    positive = positive[can_sample]
    if not len(positive):
        raise GraphError(INSUFFICIENT_CANDIDATES,
                         '训练正反馈用户均已评分全部候选电影')
    rng = np.random.default_rng(seed)
    negative_movies = _negative_samples(positive[:, 0], seen, rng)
    users = np.concatenate((positive[:, 0], positive[:, 0]))
    movies = np.concatenate((positive[:, 1], negative_movies))
    labels = np.concatenate((np.ones(len(positive), dtype=np.float32),
                             np.zeros(len(positive), dtype=np.float32)))
    order_rng = np.random.default_rng(seed + 1)

    model = WideDeepModel(
        feature_data, embedding_dim=int(parameters['embedding_dim']),
        hidden_dims=tuple(parameters['hidden_dims']),
        dropout=float(parameters['dropout']))
    optimizer = torch.optim.Adam(model.parameters(),
                                 lr=float(parameters['learning_rate']),
                                 weight_decay=float(parameters['weight_decay']))
    user_side = torch.as_tensor(feature_data['user_side'], dtype=torch.long)
    movie_genres = torch.as_tensor(feature_data['movie_genres'], dtype=torch.long)
    losses = []
    for _epoch in range(int(parameters['epochs'])):
        model.train()
        order = order_rng.permutation(len(labels))
        total_loss = 0.0
        batches = 0
        for start in range(0, len(order), int(parameters['batch_size'])):
            indexes = order[start:start + int(parameters['batch_size'])]
            user_tensor = torch.as_tensor(users[indexes], dtype=torch.long)
            movie_tensor = torch.as_tensor(movies[indexes], dtype=torch.long)
            side = user_side[user_tensor]
            genres = movie_genres[movie_tensor]
            target = torch.as_tensor(labels[indexes], dtype=torch.float32)
            optimizer.zero_grad(set_to_none=True)
            logits = model(user_tensor, movie_tensor, side, genres)
            loss = F.binary_cross_entropy_with_logits(logits, target)
            loss.backward()
            optimizer.step()
            total_loss += float(loss.detach())
            batches += 1
        losses.append(total_loss / max(batches, 1))
    model.eval()
    return model, {'train_loss': losses, 'n_positive': len(positive)}


def train_kgat(view, feature_data, parameters):
    seed = int(parameters['seed'])
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    # 与 train_wide_deep 同口径：历史不足的用户不进入 BPR 正样本
    eligible = _eligible_training_users(view, parameters)
    user_index, movie_index, seen, positives = _rating_rows(
        view, eligible_users=eligible)
    can_sample = ~seen[positives[:, 0]].all(axis=1)
    positives = positives[can_sample]
    if not len(positives):
        raise GraphError(INSUFFICIENT_CANDIDATES,
                         '训练正反馈用户均已评分全部候选电影')
    history_size = int(parameters['history_size'])
    negative_ratio = int(parameters.get('negative_ratio', 1))
    negative_sampling = parameters.get('negative_sampling', 'fixed')
    if negative_ratio < 1:
        raise GraphError(INVALID_PARAMETER,
                         'negative_ratio 必须大于等于 1')
    if negative_sampling not in ('fixed', 'per_epoch'):
        raise GraphError(INVALID_PARAMETER,
                         "negative_sampling 只能是 'fixed' 或 'per_epoch'")
    histories = _history_matrix(view, feature_data, history_size)
    rng = np.random.default_rng(seed)
    if negative_sampling == 'fixed':
        fixed_negatives = _negative_samples(
            np.repeat(positives[:, 0], negative_ratio), seen, rng)
        fixed_negatives = fixed_negatives.reshape(
            len(positives), negative_ratio)
    else:
        fixed_negatives = None

    model = KGATModel(
        feature_data, histories,
        embedding_dim=int(parameters['embedding_dim']),
        dropout=float(parameters['dropout']))
    optimizer = torch.optim.Adam(model.parameters(),
                                 lr=float(parameters['learning_rate']))
    order_rng = np.random.default_rng(seed + 1)
    losses = []
    for _epoch in range(int(parameters['epochs'])):
        model.train()
        if negative_sampling == 'per_epoch':
            epoch_negatives = _negative_samples(
                np.repeat(positives[:, 0], negative_ratio), seen, rng)
            epoch_negatives = epoch_negatives.reshape(
                len(positives), negative_ratio)
        else:
            epoch_negatives = fixed_negatives
        order = order_rng.permutation(len(positives))
        total_loss = 0.0
        batches = 0
        for start in range(0, len(order), int(parameters['batch_size'])):
            indexes = order[start:start + int(parameters['batch_size'])]
            positive_indexes = np.repeat(indexes, negative_ratio)
            batch = positives[positive_indexes]
            user_tensor = torch.as_tensor(batch[:, 0], dtype=torch.long)
            positive_tensor = torch.as_tensor(batch[:, 1], dtype=torch.long)
            negative_tensor = torch.as_tensor(
                epoch_negatives[indexes].reshape(-1), dtype=torch.long)
            history = model.histories[user_tensor]
            optimizer.zero_grad(set_to_none=True)
            positive_score = model(user_tensor, positive_tensor, history)
            negative_score = model(user_tensor, negative_tensor, history)
            bpr_loss = -F.logsigmoid(positive_score - negative_score).mean()
            user_regularization = model.user_embedding(user_tensor).pow(2).sum()
            positive_regularization = model.movie_embedding(
                positive_tensor).pow(2).sum()
            negative_regularization = model.movie_embedding(
                negative_tensor).pow(2).sum()
            regularization = (user_regularization + positive_regularization
                              + negative_regularization) / len(batch)
            loss = bpr_loss + float(parameters['l2']) * regularization
            loss.backward()
            optimizer.step()
            total_loss += float(loss.detach())
            batches += 1
        losses.append(total_loss / max(batches, 1))
    model.eval()
    return model, histories, {'train_loss': losses,
                              'n_positive': len(positives)}


def _atomic_torch_save(checkpoint, path):
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    temp_path = path + '.tmp'
    torch.save(checkpoint, temp_path)
    os.replace(temp_path, path)


def create_checkpoint(algorithm, graph, model, feature_data, parameters,
                      sidecar, histories=None, training_metrics=None):
    body = {
        'algorithm': algorithm,
        'algorithm_version': ALGORITHM_VERSION,
        'graph_version': graph['graph_version'],
        'dataset_version': graph['manifest'].get('dataset_version'),
        'T1_epoch': graph['manifest'].get('T1_epoch'),
        'iteration2_versions': checkpoint_metadata(sidecar),
        'vocab': model_vocab(feature_data),
        'parameters': parameters,
        'model_state': model.state_dict(),
        'training_metrics': training_metrics or {},
    }
    if histories is not None:
        body['histories'] = torch.as_tensor(
            np.asarray(histories, dtype=np.int64), dtype=torch.long)
    return body


def fit_payload(graph, view, sidecar, feature_data, algorithm, parameters):
    if algorithm == 'wide_deep':
        model, metrics = train_wide_deep(view, feature_data, parameters)
        return create_checkpoint(algorithm, graph, model, feature_data,
                                 parameters, sidecar,
                                 training_metrics=metrics)
    if algorithm == 'kgat':
        model, histories, metrics = train_kgat(
            view, feature_data, parameters)
        return create_checkpoint(algorithm, graph, model, feature_data,
                                 parameters, sidecar, histories=histories,
                                 training_metrics=metrics)
    raise GraphError(ALGORITHM_NOT_READY, '未知推荐算法: %s' % algorithm)

