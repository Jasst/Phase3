# -*- coding: utf-8 -*-
"""Замороженный eval-набор агента: 50 детерминированных задач и метрики SELFDEV §8.

Запуск:
    python eval/agent_eval.py
    python eval/agent_eval.py --out eval/results/agent_eval.json
    python eval/agent_eval.py --baseline eval/results/agent_base.json

Набор не требует сети и LLM: TriplexMemory на HashEncoder, ThoughtLog, EpisodeStore,
SkillLedger, Workspace и CodeAccess на временном мини-репозитории. Каждая задача
измеряется по времени, а вызов инструмента пишется в MetricsLog. ``task_success``
считается по фактическим ответам, а не по самооценке модели. ``regression_rate`` —
доля задач, которые в baseline прошли, а сейчас упали; без --baseline baseline —
замороженные ожидания набора (все задачи должны проходить).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from pulsenet.metrics import MetricsLog, collect_report, safe_ratio  # noqa: E402
from pulsenet.selfdev import Episode, EpisodeStore, SkillLedger  # noqa: E402
from pulsenet.triplex import HashEncoder, TriplexMemory  # noqa: E402
from pulsenet.unified_mcp.code import CodeAccess, parse_roots  # noqa: E402
from pulsenet.workspace import Workspace  # noqa: E402

UID = "eval"
TASKS_PATH = os.path.join(ROOT, "eval", "agent_tasks.jsonl")

# ---------------------------------------------------------------------------
# Замороженная база знаний: одна и та же при каждом запуске.
# ---------------------------------------------------------------------------
KB_SENTENCES = [
    "Алиса работает в Lab.",
    "Lab находится в Москве.",
    "Иван работает в Lab.",
    "Lab использует Python.",
    "Python применяется в PulseNet.",
    "PulseNet хранит память в SQLite.",
    "Борис руководит Lab.",
    "Москва находится в России.",
    "Офис относится к Lab.",
    "Офис находится на Тверской.",
    "Проект Phase3 использует MCP.",
    "MCP написан на Python.",
    "Алиса пьёт чай.",
    "Чай пьют утром.",
]
KB_TEXT = " ".join(KB_SENTENCES)

# (s, r, o, цитата из KB_TEXT) — цитата задаёт честный span в документе.
KB_FACTS = [
    ("Алиса", "работает_в", "Lab", "Алиса работает в Lab"),
    ("Lab", "находится_в", "Москва", "Lab находится в Москве"),
    ("Иван", "работает_в", "Lab", "Иван работает в Lab"),
    ("Lab", "использует", "Python", "Lab использует Python"),
    ("Python", "применяется_в", "PulseNet", "Python применяется в PulseNet"),
    ("PulseNet", "хранит_память_в", "SQLite", "PulseNet хранит память в SQLite"),
    ("Борис", "руководит", "Lab", "Борис руководит Lab"),
    ("Москва", "находится_в", "Россия", "Москва находится в России"),
    ("Офис", "относится_к", "Lab", "Офис относится к Lab"),
    ("Офис", "находится_на", "Тверская", "Офис находится на Тверской"),
    ("Phase3", "использует", "MCP", "Проект Phase3 использует MCP"),
    ("MCP", "написан_на", "Python", "MCP написан на Python"),
    ("Алиса", "пьёт", "чай", "Алиса пьёт чай"),
    ("чай", "пьют_в", "утро", "Чай пьют утром"),
]

CODE_FILES = {
    "pkg/__init__.py": "",
    "pkg/core.py": (
        '# -*- coding: utf-8 -*-\n'
        '"""Core connections."""\n'
        'TIMEOUT = 30\n\n'
        'def connect(host, port):\n'
        '    target = f"{host}:{port}"\n'
        '    return target\n\n'
        'def check_health(client):\n'
        '    result = client.ping(TIMEOUT)\n'
        '    if not result:\n'
        '        return False\n'
        '    return True\n\n'
        'class Session:\n'
        '    def __init__(self, host):\n'
        '        self.host = host\n\n'
        '    def open(self):\n'
        '        return connect(self.host, 80)\n\n'
        '    @staticmethod\n'
        '    def execute(query):\n'
        '        return query.strip()\n'
    ),
    "pkg/api.py": (
        'from .core import Session, check_health, connect\n\n'
        'def handle_request(host, query):\n'
        '    conn = connect(host, 80)\n'
        '    session = Session(conn)\n'
        '    status = check_health(session)\n'
        '    if not status:\n'
        '        return {"error": "unhealthy"}\n'
        '    return {"query": session.execute(query)}\n\n'
        'def reconnect(host):\n'
        '    first = connect(host, 80)\n'
        '    second = connect(host, 81)\n'
        '    return first or second\n'
    ),
    "pkg/routes.py": (
        'from .api import handle_request\n\n'
        'ROUTES = {}\n\n'
        'def route(path):\n'
        '    def deco(fn):\n'
        '        ROUTES[path] = fn\n'
        '        return fn\n'
        '    return deco\n\n'
        '@route("/health")\n'
        'def health():\n'
        '    return {"ok": True}\n\n'
        '@route("/query")\n'
        'def query(host, text):\n'
        '    return handle_request(host, text)\n'
    ),
    "pkg/util.py": (
        'def helper(value):\n'
        '    return value\n'
    ),
    "tests/test_core.py": (
        'from pkg.core import check_health, connect\n\n'
        'def test_connect():\n'
        '    assert connect("localhost", 80) == "localhost:80"\n\n'
        'def test_health():\n'
        '    class Client:\n'
        '        def ping(self, timeout):\n'
        '            return timeout > 0\n'
        '    assert check_health(Client())\n'
    ),
    "docs/notes.md": (
        "# Notes\n\n"
        "connect and check_health are the main entry points.\n"
    ),
    ".env": "SECRET_SHOULD_NOT_BE_READ=1\n",
    "data/private.txt": "private notes\n",
}

SKILLS = [
    {
        "name": "graph-recall",
        "kind": "skill_candidate",
        "title": "Поиск по графу памяти",
        "trigger": "нужно найти факт или путь в памяти по запросу и цели",
        "body": (
            "1. Сформулируйте запрос и цель.\n"
            "2. Вызовите triplex_think с k=5 и steps=3.\n"
            "3. Сверьте найденный факт с первоисточником."
        ),
        "thought_ids": ["eval-skill-graph"],
    },
    {
        "name": "code-navigation",
        "kind": "skill_candidate",
        "title": "Навигация по коду",
        "trigger": "нужно найти определение, использование или фрагмент кода",
        "body": (
            "1. Уточните корень через whoami.\n"
            "2. Найдите символ через code_audit или code_references.\n"
            "3. Прочитайте фрагмент через code_glob с SHA-256."
        ),
        "thought_ids": ["eval-skill-code"],
    },
]


def _load_tasks(path: str) -> List[dict]:
    rows: List[dict] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    if not 40 <= len(rows) <= 60:
        raise ValueError(f"набор должен содержать 40–60 задач, а не {len(rows)}")
    ids = [str(r.get("id") or "") for r in rows]
    if any(not x for x in ids) or len(set(ids)) != len(ids):
        raise ValueError("у задач должны быть уникальные id")
    return rows


def _estimate_tokens(text: str) -> int:
    return max(1, (len(text or "") + 3) // 4)


def _setup_memory(root: str) -> Tuple[TriplexMemory, Dict[Tuple[str, str, str], str], str]:
    mem = TriplexMemory(root, encoder=HashEncoder(256))
    for rel in sorted({r for _s, r, _o, _q in KB_FACTS}):
        mem.define_relation(rel)
    doc = mem.ingest(KB_TEXT)
    doc_id = str(doc["doc_id"])
    ids: Dict[Tuple[str, str, str], str] = {}
    for s, r, o, quote in KB_FACTS:
        start = KB_TEXT.index(quote)
        source = {"doc_id": doc_id, "span": [start, start + len(quote)]}
        res = mem.assert_triple(s, r, o, source=source, confidence=0.85)
        if res.get("status") != "ok" or not res.get("fact_id"):
            raise RuntimeError(f"не удалось засеять факт {(s, r, o)}: {res}")
        ids[(s, r, o)] = str(res["fact_id"])
    return mem, ids, doc_id


def _setup_code(root: str) -> CodeAccess:
    for rel, text in CODE_FILES.items():
        path = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    try:
        _git(root, "init", "-q")
        _git(root, "-c", "user.name=Eval", "-c", "user.email=eval@example.invalid",
             "add", "-A")
        _git(root, "-c", "user.name=Eval", "-c", "user.email=eval@example.invalid",
             "commit", "-q", "-m", "fixture")
    except Exception:  # noqa: BLE001 — git-задачи честно упадут, если git недоступен
        pass
    return CodeAccess(parse_roots(f"proj={root}"), allowed_users={UID})


def _git(repo: str, *args: str) -> str:
    proc = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=20)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"git {' '.join(args)} failed")
    return proc.stdout


def _setup_skills(root: str) -> Tuple[Workspace, SkillLedger]:
    ws = Workspace(root)
    ledger = SkillLedger(root, UID, ws, {"min_runs": 3, "min_rate": 0.8,
                                         "min_strong": 1.0})
    for impulse in SKILLS:
        out = ledger.observe(impulse)
        name = str(out.get("name") or impulse["name"])
        if out.get("status") not in ("candidate", "merged"):
            raise RuntimeError(f"навык {name} не создан: {out}")
        for i in range(3):
            ledger.signal(name, True, "tests", "seed eval harness",
                          episode_id=f"seed:{name}:{i}")
        promoted = ledger.promote(name)
        if promoted.get("status") != "promoted":
            raise RuntimeError(f"навык {name} не продвинут: {promoted}")
    return ws, ledger


class _Runner:
    def __init__(self, tmp: str):
        self.tmp = tmp
        self.data_dir = os.path.join(tmp, "data")
        self.metrics = MetricsLog(self.data_dir)
        mem_root = os.path.join(tmp, "memory")
        self.mem, self.fact_ids, self.doc_id = _setup_memory(mem_root)
        self.code_root = os.path.join(tmp, "repo")
        self.code = _setup_code(self.code_root)
        self.ws, self.ledger = _setup_skills(os.path.join(tmp, "ws"))
        self.episodes = EpisodeStore(os.path.join(tmp, "ws"), UID)
        self.tool_calls = 0
        self.tool_errors = 0
        self.think_results: List[dict] = []

    def _call(self, name: str, fn: Callable[..., Any], *args, **kwargs) -> Any:
        started = time.perf_counter()
        ok = True
        error = ""
        try:
            res = fn(*args, **kwargs)
            if isinstance(res, dict):
                ok = str(res.get("status") or "ok").lower() not in ("error", "failed")
                if not ok:
                    error = str(res.get("message") or res.get("error") or res.get("status"))
        except Exception as exc:  # noqa: BLE001 — ошибка становится метрикой, а не падением
            ok = False
            error = f"{type(exc).__name__}: {exc}"
            res = {"status": "error", "message": error}
        ms = (time.perf_counter() - started) * 1000.0
        try:
            chars = len(json.dumps(res, ensure_ascii=False, default=str))
        except Exception:  # noqa: BLE001
            chars = 0
        self.metrics.record(UID, name, ok, ms, chars=chars, error=error)
        self.tool_calls += 1
        if not ok:
            self.tool_errors += 1
        return res

    # ---------- обработчики видов задач ----------

    def _fact_id(self, expect: dict) -> str:
        key = tuple(str(x) for x in (expect.get("fact") or []))
        if len(key) != 3 or key not in self.fact_ids:
            raise KeyError(f"неизвестный факт в задаче: {key}")
        return self.fact_ids[key]

    def _run_think(self, task: dict) -> Tuple[bool, str, dict]:
        scope = f"eval:{task['id']}"
        res = self._call("triplex_think", self.mem.think, task["query"],
                         goal=task.get("goal", ""), k=5, steps=3, scope=scope)
        fid = self._fact_id(task.get("expect") or {})
        facts = res.get("facts") or []
        all_ids = [str(f.get("fact_id") or "") for f in facts]
        top_ids = all_ids[:5]
        path_ids = [str(f.get("fact_id") or "") for f in (res.get("path") or [])]
        rank = all_ids.index(fid) + 1 if fid in all_ids else None
        # Задача успешна, если нужный факт есть в ответе triplex_think; rank/top5
        # отдельно показывают, насколько высоко поиск его поднял.
        ok = res.get("status") == "ok" and rank is not None
        self.think_results.append({
            "id": task["id"], "scope": scope, "thought_id": str(res.get("thought_id") or ""),
            "fact_ids": path_ids or top_ids[:5], "ok": ok,
        })
        matched = next((str(f.get("text") or "") for f in facts
                        if str(f.get("fact_id") or "") == fid), "")
        answer = matched or " | ".join(str(f.get("text") or "") for f in facts[:3])
        return ok, answer, {"fact_id": fid, "rank": rank, "top5": fid in top_ids}

    def _run_recall(self, task: dict) -> Tuple[bool, str, dict]:
        res = self._call("triplex_recall", self.mem.recall, task["query"],
                         k_facts=5, min_fact_confidence=0.35)
        fid = self._fact_id(task.get("expect") or {})
        facts = res.get("facts") or []
        all_ids = [str(f.get("fact_id") or "") for f in facts]
        ids = all_ids[:5]
        rank = all_ids.index(fid) + 1 if fid in all_ids else None
        ok = res.get("status") == "ok" and fid in ids
        matched = next((str(f.get("text") or "") for f in facts
                        if str(f.get("fact_id") or "") == fid), "")
        answer = matched or " | ".join(str(f.get("text") or "") for f in facts[:3])
        return ok, answer, {"fact_id": fid, "returned": len(facts),
                            "rank": rank, "top5": fid in ids}

    def _run_evidence(self, task: dict) -> Tuple[bool, str, dict]:
        res = self._call("triplex_facts", self.mem.list_facts, 200)
        fid = self._fact_id(task.get("expect") or {})
        expected_quote = str((task.get("expect") or {}).get("quote") or "")
        fact = next((f for f in (res if isinstance(res, list) else [])
                     if str(f.get("fact_id") or "") == fid), None)
        quote = ""
        if fact:
            source = fact.get("source") or {}
            doc = self.mem.docs.docs.get(str(source.get("doc_id") or ""))
            span = source.get("span") or []
            if doc is not None and len(span) == 2:
                a, b = int(span[0]), int(span[1])
                if 0 <= a <= b <= len(doc.text):
                    quote = doc.text[a:b]
        ok = bool(fact and quote and expected_quote and expected_quote in quote)
        return ok, quote, {"fact_id": fid, "quote": quote}

    def _run_health(self, task: dict) -> Tuple[bool, str, dict]:
        res = self._call("triplex_health", self.mem.health)
        exp = task.get("expect") or {}
        facts = res.get("facts") or {}
        rels = res.get("relations") or {}
        ok = (res.get("status") is None or res.get("status") == "ok") and \
             int(facts.get("active") or 0) >= int(exp.get("active_min") or 0) and \
             int(facts.get("low_confidence") or 0) <= int(exp.get("low_confidence_max") or 0) and \
             int(rels.get("clause_like") or 0) <= int(exp.get("clause_like_max") or 0)
        answer = json.dumps({"facts": facts, "relations": rels}, ensure_ascii=False)
        return ok, answer[:500], {"active": facts.get("active")}

    def _run_quality(self, task: dict) -> Tuple[bool, str, dict]:
        res = self._call("memory_quality", self.mem.quality)
        exp = task.get("expect") or {}
        score = res.get("score")
        ok = score is not None and float(score) >= float(exp.get("min_score") or 0.0)
        answer = json.dumps({"score": score, "components": res.get("components")},
                            ensure_ascii=False)
        return ok, answer[:500], {"score": score}

    def _run_stats(self, task: dict) -> Tuple[bool, str, dict]:
        res = self._call("triplex_stats", self.mem.stats)
        exp = task.get("expect") or {}
        ok = int(res.get("facts_active") or 0) >= int(exp.get("facts_active_min") or 0) and \
             int(res.get("docs") or 0) >= int(exp.get("docs_min") or 0)
        answer = json.dumps(res, ensure_ascii=False)
        return ok, answer[:500], {"facts_active": res.get("facts_active")}

    def _run_facts(self, task: dict) -> Tuple[bool, str, dict]:
        res = self._call("triplex_facts", self.mem.list_facts, 100)
        exp = task.get("expect") or {}
        rows = res if isinstance(res, list) else []
        ok = len(rows) >= int(exp.get("count_min") or 0)
        answer = f"facts={len(rows)}"
        return ok, answer, {"count": len(rows)}

    def _run_code(self, task: dict) -> Tuple[bool, str, dict]:
        kind = task["kind"]
        args = dict(task.get("args") or {})
        if kind == "code_audit":
            res = self._call("code_audit", self.code.audit, UID, **args)
        elif kind == "code_glob":
            res = self._call("code_glob", self.code.glob_read, UID, **args)
        elif kind == "code_references":
            res = self._call("code_references", self.code.references, UID, **args)
        elif kind == "code_tree":
            res = self._call("code_tree", self.code.tree, UID, **args)
        elif kind == "code_git":
            res = self._call("code_git", self.code.git, UID, **args)
        else:
            raise ValueError(f"неизвестный code-kind: {kind}")
        ok, detail = _check_code(res, task.get("expect") or {})
        answer = json.dumps(
            {k: res.get(k) for k in ("status", "tool", "audit", "definitions", "usage_count",
                                     "count", "clean", "branch", "entries") if k in res},
            ensure_ascii=False, default=str,
        )[:600]
        return ok, answer, detail or {}

    def run_task(self, task: dict) -> dict:
        kind = task["kind"]
        handlers = {
            "think": self._run_think, "recall": self._run_recall,
            "evidence": self._run_evidence, "health": self._run_health,
            "quality": self._run_quality, "stats": self._run_stats,
            "facts": self._run_facts,
            "code_audit": self._run_code, "code_glob": self._run_code,
            "code_references": self._run_code, "code_tree": self._run_code,
            "code_git": self._run_code,
        }
        handler = handlers.get(kind)
        if handler is None:
            raise ValueError(f"неизвестный вид задачи: {kind}")
        started = time.perf_counter()
        error = ""
        detail: dict = {}
        try:
            ok, answer, detail = handler(task)
        except Exception as exc:  # noqa: BLE001
            ok, answer, error = False, "", f"{type(exc).__name__}: {exc}"
        elapsed_ms = max(1, int(round((time.perf_counter() - started) * 1000.0)))
        tokens = _estimate_tokens(answer)
        skill = str(task.get("skill") or "")
        skills_used: List[str] = []
        if skill:
            rec = self.ledger.detail(skill)
            if rec.get("state") == "active":
                self.ledger.record_use(skill, applied=ok)
                skills_used.append(skill)
        thought_id = ""
        fact_ids: List[str] = []
        if kind == "think":
            last = self.think_results[-1] if self.think_results else {}
            if last.get("id") == task["id"]:
                thought_id = str(last.get("thought_id") or "")
                fact_ids = [str(x) for x in (last.get("fact_ids") or [])][:10]
        ep = Episode(
            uid=UID, task=f"[{task['id']}] {task.get('goal') or task.get('query') or kind}"[:500],
            answer_chars=len(answer), thought_id=thought_id, fact_ids=fact_ids,
            skills_used=skills_used, tools=[kind], outcome="accepted" if ok else "rejected",
            failures=0 if ok else 1, confidence=float(task.get("confidence") or 0.0),
            elapsed_ms=elapsed_ms, tokens_out=tokens,
            tokens_per_sec=round(tokens * 1000.0 / elapsed_ms, 1) if elapsed_ms else 0.0,
        )
        eid = self.episodes.append(ep)
        self.episodes.add_signal(eid, "eval", 1.0 if ok else -1.0, f"eval task {task['id']}")
        if skill and skills_used:
            self.ledger.signal(skill, ok, "eval", f"eval task {task['id']}",
                               episode_id=eid)
        return {
            "id": task["id"], "category": str(task.get("category") or kind),
            "kind": kind, "ok": bool(ok), "ms": elapsed_ms, "skill": skill,
            "error": error, "detail": detail,
        }

    def finish_feedback(self) -> None:
        """Внешний исход мыслей записывается после задач, чтобы не менять их выдачу."""
        for row in self.think_results:
            if not row.get("fact_ids") or not row.get("thought_id"):
                continue
            val = 1.0 if row.get("ok") else -1.0
            self.mem.feedback(
                fact_ids=row["fact_ids"], valence=val, thought_id=row["thought_id"],
                scope=row["scope"], outcome="accepted" if row.get("ok") else "rejected",
            )


# ---------------------------------------------------------------------------
# Проверки code-* результатов
# ---------------------------------------------------------------------------

def _paths_from(res: dict) -> List[str]:
    out: List[str] = []
    for key in ("hits", "files", "counts", "definitions", "entries"):
        for item in res.get(key) or []:
            if isinstance(item, dict) and item.get("path"):
                out.append(str(item["path"]).replace("\\", "/"))
    return out


def _check_code(res: dict, exp: dict) -> Tuple[bool, dict]:
    if res.get("status") != "ok":
        return False, {"reason": str(res.get("message") or res.get("status"))}
    paths = _paths_from(res)
    hits = res.get("hits") or []
    detail: dict = {}
    if "paths_include" in exp:
        missing = [p for p in exp["paths_include"] if p not in paths]
        if missing:
            return False, {"missing_paths": missing}
    if "paths_absent_prefix" in exp:
        bad = [p for p in paths
               if any(p.startswith(pref.replace("\\", "/")) for pref in exp["paths_absent_prefix"])]
        if bad:
            return False, {"unexpected_paths": bad[:5]}
    if "hits_min" in exp and len(hits) < int(exp["hits_min"]):
        return False, {"hits": len(hits), "min": exp["hits_min"]}
    if "hits_max" in exp and len(hits) > int(exp["hits_max"]):
        return False, {"hits": len(hits), "max": exp["hits_max"]}
    if "symbols_include" in exp:
        symbols = " ".join(str(h.get("symbol") or h.get("match") or "") for h in hits)
        missing = [s for s in exp["symbols_include"] if s not in symbols]
        if missing:
            return False, {"missing_symbols": missing}
    if "audit_extensions_include" in exp:
        exts = (res.get("audit") or {}).get("extensions") or {}
        missing = [e for e in exp["audit_extensions_include"] if not exts.get(e)]
        if missing:
            return False, {"missing_extensions": missing}
    if "sha256_present" in exp and exp["sha256_present"]:
        has_sha = any(item.get("sha256") for item in (res.get("files") or []) + (res.get("hits") or []))
        if not has_sha:
            return False, {"reason": "sha256 отсутствует"}
    if "count_path" in exp:
        row = next((r for r in (res.get("counts") or [])
                    if str(r.get("path") or "").replace("\\", "/") == exp["count_path"]), None)
        if row is None or int(row.get("count") or 0) < int(exp.get("count_min") or 0):
            return False, {"reason": "count_path/count_min не совпали"}
    if "sort" in exp and str((res.get("audit") or {}).get("sort")) != exp["sort"]:
        return False, {"sort": (res.get("audit") or {}).get("sort")}
    if "first_hit_path" in exp:
        first = str((hits[0].get("path") if hits else "") or "").replace("\\", "/")
        if first != exp["first_hit_path"]:
            return False, {"first_path": first}
    if "max_hits_per_path" in exp:
        counts = Counter(str(h.get("path") or "").replace("\\", "/") for h in hits)
        over = {p: n for p, n in counts.items() if n > int(exp["max_hits_per_path"])}
        if over:
            return False, {"over_limit": over}
    if "truncated" in exp and bool(res.get("truncated")) != bool(exp["truncated"]):
        return False, {"truncated": res.get("truncated")}
    if "symbol_found_contains" in exp:
        want = exp["symbol_found_contains"] or {}
        sym = str(want.get("symbol") or "")
        needle = str(want.get("text") or "")
        found = any(item.get("symbol_found") and sym in str(item.get("symbol_qualname") or item.get("symbol") or "")
                    and needle in str(item.get("text") or "")
                    for item in (res.get("files") or []))
        if not found:
            return False, {"reason": f"символ {sym} с текстом {needle!r} не найден"}
    if "outline_includes" in exp:
        names = []
        for item in res.get("files") or []:
            for o in item.get("outline") or []:
                names.append(str(o.get("name") or ""))
                names.append(str(o.get("qualname") or ""))
        missing = [n for n in exp["outline_includes"] if n not in names]
        if missing:
            return False, {"missing_outline": missing}
    if "definitions_min" in exp:
        if len(res.get("definitions") or []) < int(exp["definitions_min"]):
            return False, {"definitions": len(res.get("definitions") or [])}
    if "usage_min" in exp:
        if int(res.get("usage_count") or 0) < int(exp["usage_min"]):
            return False, {"usage_count": res.get("usage_count")}
    if "definitions_path_include" in exp:
        dpaths = [str(d.get("path") or "").replace("\\", "/") for d in (res.get("definitions") or [])]
        if exp["definitions_path_include"] not in dpaths:
            return False, {"definition_paths": dpaths}
    if "entries_include" in exp:
        epaths = [str(e.get("path") or "").replace("\\", "/") for e in (res.get("entries") or [])]
        missing = [p for p in exp["entries_include"] if p not in epaths]
        if missing:
            return False, {"missing_entries": missing}
    if "entries_min" in exp and len(res.get("entries") or []) < int(exp["entries_min"]):
        return False, {"entries": len(res.get("entries") or [])}
    if "content_contains" in exp:
        texts = " ".join(str(item.get("text") or "") for item in (res.get("files") or []))
        if exp["content_contains"] not in texts:
            return False, {"reason": "текст не содержит ожидаемую подстроку"}
    if "commits_min" in exp and len(res.get("commits") or []) < int(exp["commits_min"]):
        return False, {"commits": len(res.get("commits") or [])}
    if "clean" in exp and bool(res.get("clean")) != bool(exp["clean"]):
        return False, {"clean": res.get("clean"), "entries": res.get("entries")}
    if "branch_nonempty" in exp and exp["branch_nonempty"] and not str(res.get("branch") or "").strip():
        return False, {"branch": res.get("branch")}
    return True, detail


# ---------------------------------------------------------------------------
# Сборка отчёта
# ---------------------------------------------------------------------------

def _regression_rate(results: List[dict], baseline: Optional[dict]) -> Tuple[Optional[float], str]:
    if not baseline:
        # Замороженные ожидания: каждая задача набора должна проходить.
        failed = sum(1 for r in results if not r.get("ok"))
        return (round(failed / len(results), 4) if results else None,
                "frozen_expectations")
    prev = {str(r.get("id")): bool(r.get("ok"))
            for r in (baseline.get("results") or []) if isinstance(r, dict)}
    if not prev:
        failed = sum(1 for r in results if not r.get("ok"))
        return (round(failed / len(results), 4) if results else None,
                "frozen_expectations(empty_baseline)")
    passed_before = [r for r in results if prev.get(str(r.get("id"))) is True]
    regressed = sum(1 for r in passed_before if not r.get("ok"))
    return safe_ratio(regressed, len(passed_before)), "file"


def run_eval(tasks_path: str = TASKS_PATH, baseline_path: str = "") -> dict:
    tasks = _load_tasks(tasks_path)
    baseline = None
    if baseline_path:
        with open(baseline_path, encoding="utf-8") as fh:
            baseline = json.load(fh)
    tmp = tempfile.mkdtemp(prefix="pulsenet_agent_eval_")
    runner = _Runner(tmp)
    started = time.perf_counter()
    results: List[dict] = []
    for task in tasks:
        results.append(runner.run_task(task))
    runner.finish_feedback()
    total_wall_ms = round((time.perf_counter() - started) * 1000.0, 2)

    passed = sum(1 for r in results if r.get("ok"))
    task_success = round(passed / len(results), 4) if results else None
    tool_stats = runner.metrics.summary(UID, kind="tool", limit=20000)
    report = collect_report(UID, runner.metrics, memory=runner.mem,
                            episodes=runner.episodes, ledger=runner.ledger, limit=20000)
    ep_stats = runner.episodes.stats()
    thought_stats = runner.mem.thoughts.stats()
    regression_rate, baseline_source = _regression_rate(results, baseline)

    by_cat: Dict[str, dict] = {}
    for r in results:
        cat = by_cat.setdefault(r["category"], {"total": 0, "passed": 0,
                                                "top5_total": 0, "top5_passed": 0,
                                                "total_ms": 0})
        cat["total"] += 1
        cat["passed"] += 1 if r.get("ok") else 0
        if isinstance((r.get("detail") or {}).get("top5"), bool):
            cat["top5_total"] += 1
            cat["top5_passed"] += 1 if r["detail"]["top5"] else 0
        cat["total_ms"] += int(r.get("ms") or 0)
    top5_total = sum(row["top5_total"] for row in by_cat.values())
    top5_passed = sum(row["top5_passed"] for row in by_cat.values())
    for row in by_cat.values():
        row["task_success"] = round(row["passed"] / row["total"], 4) if row["total"] else None
        row["top5_hit_rate"] = (round(row["top5_passed"] / row["top5_total"], 4)
                                if row["top5_total"] else None)
        row["avg_ms"] = round(row["total_ms"] / row["total"], 2) if row["total"] else None
        row.pop("total_ms", None)
        row.pop("top5_total", None)
        row.pop("top5_passed", None)

    metrics_block = {
        "retrieval_top5_hit_rate": (round(top5_passed / top5_total, 4)
                                    if top5_total else None),
        "retrieval_top5_tasks": top5_total,
        "task_success": task_success,
        "tool_error_rate": tool_stats.get("error_rate"),
        "time_to_answer": {
            "unit": "ms",
            "mean_ms": ep_stats.get("time_to_answer_ms"),
            "p50_ms": (ep_stats.get("latency_ms") or {}).get("p50_ms"),
            "p95_ms": (ep_stats.get("latency_ms") or {}).get("p95_ms"),
            "max_ms": (ep_stats.get("latency_ms") or {}).get("max_ms"),
            "tasks": len(results),
        },
        "skill_reuse_rate": ep_stats.get("skill_reuse_rate"),
        "regression_rate": regression_rate,
        "baseline_source": baseline_source,
        "self_reinforcement_ratio": ep_stats.get("self_reinforcement_ratio"),
        "brier": ep_stats.get("brier"),
        "speed": {
            "total_wall_ms": total_wall_ms,
            "tool_calls": tool_stats.get("calls"),
            "tool_errors": tool_stats.get("errors"),
            "latency_ms": tool_stats.get("latency_ms"),
            "latency_score": tool_stats.get("latency_score"),
            "chars_per_sec": tool_stats.get("chars_per_sec"),
            "tokens_per_sec": ep_stats.get("tokens_per_sec"),
            "tokens_note": "tokens_out/tokens_per_sec — оценка по длине ответа, без LLM-генерации",
            "by_tool": tool_stats.get("by_tool"),
        },
        "quality": {
            "memory_score": (report.get("quality", {}).get("memory") or {}).get("score"),
            "thought_acceptance": thought_stats.get("acceptance_rate"),
            "retrieval_success": thought_stats.get("retrieval_success"),
            "skill_effectiveness": report["intelligence"]["components"].get(
                "skill_effectiveness", {}).get("value"),
        },
    }
    return {
        "suite": "pulsenet-agent-eval",
        "version": 1,
        "tasks_file": os.path.relpath(tasks_path, ROOT).replace("\\", "/"),
        "tasks_total": len(results),
        "tasks_passed": passed,
        "metrics": metrics_block,
        "intelligence": report["intelligence"],
        "by_category": by_cat,
        "failures": [{"id": r["id"], "category": r["category"], "detail": r.get("detail") or r.get("error")}
                     for r in results if not r.get("ok")],
        "results": results,
        "ok": passed == len(results),
    }


def main(argv: Optional[List[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(description="Замороженный eval агента (50 задач)")
    parser.add_argument("--tasks", default=TASKS_PATH, help="JSONL с задачами")
    parser.add_argument("--baseline", default="", help="JSON прошлого запуска для regression_rate")
    parser.add_argument("--out", default="", help="сохранить отчёт в файл")
    args = parser.parse_args(argv)
    out = run_eval(args.tasks, args.baseline)
    text = json.dumps(out, ensure_ascii=False, indent=2, default=str)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
