# -*- coding: utf-8 -*-
"""Индексы ТРИПЛЕКСИИ (Stage 1 брифа).

LSHIndex  — бинарные коды sign(P·e), P 512×dim, фиксированный seed (матрица P из брифа).
            Кандидаты по расстоянию Хэмминга.
VectorIndex — точный косинус по матрице (flat). HNSW в брифе — оптимизация поверх этого же
            интерфейса; здесь exact-поиск даёт эталон для измерения recall (G2).
rrf         — Reciprocal Rank Fusion, score(d)=Σ 1/(k+rank), k=60 по брифу.
"""
from __future__ import annotations

from typing import Dict, Hashable, List, Optional, Sequence, Tuple

import numpy as np

_POP = np.array([bin(i).count("1") for i in range(256)], dtype=np.int32)


class LSHIndex:
    """Бинарный LSH с непрерывной матрицей кодов.

    ``codes`` остаётся словарём для совместимости и аудита, но поиск идёт по
    буферу ``_buf``: раньше каждый topk собирал ``np.stack`` всех кодов, и на
    100k векторов это давало сотни миллисекунд на один вызов.
    """

    def __init__(self, dim: int, bits: int = 512, seed: int = 20260101):
        self.dim = dim
        self.bits = bits
        bytelen = (bits + 7) // 8
        rng = np.random.default_rng(seed)           # фиксированный seed обязателен для I6
        self.P = rng.standard_normal((bits, dim)).astype(np.float32)
        self.codes: Dict[Hashable, np.ndarray] = {}
        self._keys: List[Hashable] = []
        self._pos: Dict[Hashable, int] = {}
        self._buf = np.zeros((0, bytelen), dtype=np.uint8)
        self._mat: Optional[np.ndarray] = None
        self._mat_n = -1

    def encode(self, vec: np.ndarray) -> np.ndarray:
        bits = (self.P @ vec) > 0
        return np.packbits(bits)                    # bits/8 байт

    def add(self, key: Hashable, vec: np.ndarray) -> None:
        code = self.encode(vec)
        self.codes[key] = code
        pos = self._pos.get(key)
        if pos is not None:
            self._buf[pos] = code
            return
        n = len(self._keys)
        if n >= self._buf.shape[0]:
            grown = np.zeros((max(16, 2 * self._buf.shape[0]), self._buf.shape[1]), dtype=np.uint8)
            grown[:n] = self._buf[:n]
            self._buf = grown
        self._buf[n] = code
        self._pos[key] = n
        self._keys.append(key)
        self._mat = None

    def remove(self, key: Hashable) -> None:
        self.codes.pop(key, None)
        pos = self._pos.pop(key, None)
        if pos is None:
            return
        last = len(self._keys) - 1
        if pos != last:
            moved = self._keys[last]
            self._keys[pos] = moved
            self._pos[moved] = pos
            self._buf[pos] = self._buf[last]
        self._keys.pop()
        self._mat = None

    def _matrix(self) -> np.ndarray:
        if self._mat is None or self._mat_n != len(self._keys):
            self._mat = self._buf[:len(self._keys)]
            self._mat_n = len(self._keys)
        return self._mat

    def topk(self, vec: np.ndarray, k: int, allowed: Optional[set] = None) -> List[Hashable]:
        n = len(self._keys)
        if not n:
            return []
        q = self.encode(vec)
        mat = self._matrix()
        if allowed is None:
            idx = None
            dist = _POP[np.bitwise_xor(mat, q)].sum(axis=1)
        else:
            # allowed обычно в разы меньше индекса: собираем только его позиции,
            # вместо маски на весь массив и проверки каждого ключа.
            pos = [self._pos[key] for key in allowed if key in self._pos]
            if not pos:
                return []
            idx = np.fromiter(pos, dtype=np.int64, count=len(pos))
            dist = _POP[np.bitwise_xor(mat[idx], q)].sum(axis=1)
        order = np.argsort(dist, kind="stable")[:k]
        if idx is None:
            return [self._keys[i] for i in order]
        return [self._keys[int(idx[i])] for i in order]


class VectorIndex:
    """Точный косинус. Векторы лежат в буфере с ростом вдвое: добавление амортизированно O(1),
    а не O(N) как при пересоздании матрицы на каждый вектор (раньше 8k векторов — 10 с)."""

    def __init__(self, dim: int):
        self.dim = dim
        self.keys: List[Hashable] = []
        self.pos: Dict[Hashable, int] = {}
        self._buf = np.zeros((0, dim), dtype=np.float32)

    @property
    def mat(self) -> np.ndarray:
        return self._buf[:len(self.keys)]

    def add(self, key: Hashable, vec: np.ndarray) -> None:
        v = vec.astype(np.float32).reshape(-1)
        if key in self.pos:
            self._buf[self.pos[key]] = v
            return
        n = len(self.keys)
        if n >= self._buf.shape[0]:
            grown = np.zeros((max(16, 2 * self._buf.shape[0]), self.dim), dtype=np.float32)
            grown[:n] = self._buf[:n]
            self._buf = grown
        self._buf[n] = v
        self.pos[key] = n
        self.keys.append(key)

    def __len__(self) -> int:
        return len(self.keys)

    def topk(self, vec: np.ndarray, k: int, allowed: Optional[set] = None) -> List[Tuple[Hashable, float]]:
        if not self.keys:
            return []
        v = vec.astype(np.float32)
        if allowed is None:
            idx = np.arange(len(self.keys), dtype=np.int64)
        else:
            idx = np.fromiter((i for i, key in enumerate(self.keys) if key in allowed),
                              dtype=np.int64)
            if idx.size == 0:
                return []
        # В больших индексах allowed часто мало: не тратим BLAS на весь массив.
        sims = self.mat[idx] @ v
        order = np.argsort(-sims, kind="stable")[:k]
        return [(self.keys[int(idx[j])], float(sims[j])) for j in order]


def rrf(rank_lists: Sequence[Sequence[Hashable]], k: int = 60) -> List[Tuple[Hashable, float]]:
    """Reciprocal Rank Fusion. Ранги с 1. Порядок при равенстве — по первому появлению (детерминизм)."""
    scores: Dict[Hashable, float] = {}
    first: Dict[Hashable, int] = {}
    n = 0
    for lst in rank_lists:
        for rank, key in enumerate(lst, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
            if key not in first:
                first[key] = n
                n += 1
    return sorted(scores.items(), key=lambda kv: (-kv[1], first[kv[0]]))
