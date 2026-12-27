# -*- coding: utf-8 -*-
"""S-слой: реестр навыков с воротами продвижения и отката.

Навык — не заметка. У него есть состояние (`candidate` → `active` → `deprecated`),
история применений и **внешние** подтверждения. Продвинуть навык можно только если:

1. он применялся не меньше `min_runs` раз;
2. есть хотя бы одно сильное внешнее подтверждение (пользователь или тесты);
3. доля успехов не ниже `min_rate`;
4. нет двух провалов подряд;
5. eval-проверка не даёт регрессии.

Самооценка модели (`source=model`) пишется в журнал, но имеет вес 0 и не может
продвинуть навык. Это главная защита от самоподкрепления.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, Iterable, List, Optional

from .episodes import SOURCE_WEIGHT

SKILL_STATES = ("candidate", "active", "deprecated")
_SAFE_UID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}


def slugify(text: str) -> str:
    """Имя навыка из русского/английского заголовка. Стабильно и безопасно для пути."""
    raw = str(text or "").strip().lower()
    out = "".join(_TRANSLIT.get(ch, ch) for ch in raw)
    out = re.sub(r"[^a-z0-9]+", "-", out).strip("-")
    out = re.sub(r"-{2,}", "-", out)[:48].strip("-")
    if len(out) < 2 or not out[0].isalpha():
        seed = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
        out = ("skill-" + seed) if not out else ("sk-" + out)[:48]
    return out if _SLUG.match(out) else ("skill-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8])


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _rate(rec: "SkillRecord") -> float:
    denom = rec.success + rec.failure
    return round(rec.success / denom, 3) if denom > 0 else 0.0


_STEP_LINE = re.compile(r"(?m)^\s*(?:\d+[.)]|[-*])\s+\S")
_STEP_HEAD = re.compile(r"(?mi)^#{1,4}\s*(?:шаг|steps|порядок|процедура|workflow|как)\b")
_ACTION_WORD = re.compile(
    r"\b(?:сначала|затем|потом|вызови|используй|проверь|сохрани|запусти|открой|"
    r"сравни|подтверди|запиши|прочитай|найди|получи|перечисли|отметь|передай)\w*",
    re.IGNORECASE)


def skill_quality_reason(title: str, description: str, body: str) -> str:
    """Почему импульс не годится в навык. Пустая строка — качество приемлемо.

    Авто-навык должен быть процедурой, а не сырым пользовательским запросом.
    Три «impuls-*» навыка в рабочем каталоге были именно запросами («попробуй
    найди…», «ты осознаёшь…?») с завышенным strong_success. Такой текст нельзя
    применять повторно, поэтому кандидат отсекается ещё на входе.
    """
    text = str(body or "").strip()
    if len(text) < 24:
        return "body_too_short"
    steps = len(_STEP_LINE.findall(text))
    actions = len(_ACTION_WORD.findall(text))
    has_head = bool(_STEP_HEAD.search(text))
    if steps < 2 and actions < 3 and not (has_head and actions >= 1):
        return "no_procedure"
    low = (str(title or "") + "\n" + str(description or "") + "\n" + text).lower()
    # Вопросы без шагов — это запрос к ассистенту, а не воспроизводимый навык.
    if "?" in low and steps < 2 and actions < 2:
        return "looks_like_question"
    return ""


def history_eval(rec: "SkillRecord") -> dict:
    """Слабая проверка по истории, когда внешнего eval-набора ещё нет.

    Честно помечается `source=history`: это не holdout, а нижняя граница.
    """
    rate = _rate(rec)
    return {"margin": round(rate - 0.5, 3), "regressions": 0, "source": "history",
            "note": "по истории применений; для сильного гейта нужен отложенный набор"}


@dataclass
class SkillRecord:
    name: str
    title: str = ""
    description: str = ""
    body: str = ""
    state: str = "candidate"
    source: str = "impulse"
    created: str = ""
    updated: str = ""
    runs: int = 0                 # взвешенное число подтверждённых применений
    success: float = 0.0          # взвешенные успехи
    failure: float = 0.0          # взвешенные провалы
    strong_success: float = 0.0   # только user/tests
    streak_fail: int = 0
    uses: int = 0                 # сколько раз навык подгружали/вызывали
    applies: int = 0              # сколько раз навык отмечен реально применённым в задаче
    last_used: str = ""
    last_signal: str = ""
    last_source: str = ""
    signal_log: List[dict] = field(default_factory=list)  # последние сигналы: ts, source, ok, note, episode_id
    eval_margin: Optional[float] = None
    eval_source: str = ""
    eval_runs: int = 0
    version: int = 0
    evidence: List[str] = field(default_factory=list)
    thoughts: List[str] = field(default_factory=list)
    open_questions: List[str] = field(default_factory=list)
    reason: str = ""
    lessons: List[str] = field(default_factory=list)   # причины неудач из signal(ok=False)
    pending: Optional[dict] = None                     # предложенная новая версия тела

    def as_dict(self) -> dict:
        return asdict(self)


class SkillLedger:
    """Файловый реестр навыков пользователя: `<root>/users/<uid>/skills.json`."""

    def __init__(self, root: str, uid: Optional[str] = "", workspace=None,
                 cfg: Optional[dict] = None):
        self.root = os.path.abspath(root)
        self.uid = (uid or "").strip() or "shared"
        if not _SAFE_UID.match(self.uid):
            raise ValueError("некорректный uid для реестра навыков")
        self.workspace = workspace
        self.cfg = {"min_runs": 3, "min_rate": 0.8, "min_strong": 1.0, "min_margin": 0.0}
        self.cfg.update({k: v for k, v in (cfg or {}).items() if k in self.cfg})
        self.path = os.path.join(self.root, "users", self.uid, "skills.json")
        self._lock = threading.RLock()

    # ---------- файл ----------

    def _load(self) -> Dict[str, SkillRecord]:
        if not os.path.isfile(self.path):
            return {}
        with self._lock:
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
            except (OSError, json.JSONDecodeError):
                return {}
        rows = (raw or {}).get("skills") if isinstance(raw, dict) else None
        out: Dict[str, SkillRecord] = {}
        for name, row in (rows or {}).items():
            try:
                rec = SkillRecord(**row)
            except TypeError:
                continue
            if rec.state not in SKILL_STATES:
                rec.state = "candidate"
            out[str(name)] = rec
        return out

    def _save(self, skills: Dict[str, SkillRecord]) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        payload = {"version": 1, "uid": self.uid, "saved": _now(),
                   "skills": {n: r.as_dict() for n, r in skills.items()}}
        with self._lock:
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
            os.replace(tmp, self.path)

    # ---------- наблюдение ----------

    def observe(self, impulse: dict, episode_id: str = "") -> dict:
        """Кандидат из `impulse_candidates`: создать или дополнить свидетельства."""
        if not isinstance(impulse, dict):
            return {"status": "skipped", "reason": "impulse_not_dict"}
        # Не превращать kind=note в навык: только skill_candidate (или явно без kind).
        kind = str(impulse.get("kind") or "skill_candidate").strip()
        if kind != "skill_candidate":
            return {"status": "skipped", "reason": "not_skill_candidate", "kind": kind}
        title = str(impulse.get("title") or impulse.get("trigger") or "").strip()
        if not title:
            return {"status": "skipped", "reason": "empty_title"}
        name = str(impulse.get("name") or "").strip()
        if not name or not _SLUG.match(name):
            name = slugify(title)
        description = str(impulse.get("trigger") or title).strip()[:300]
        if len(description) < 10:
            description = (description + " — проверенный порядок действий")[:300]
        body = str(impulse.get("body") or "").strip()[:12000]
        if not body:
            body = f"# {title}\n\n{description}\n"
        with self._lock:
            skills = self._load()
            rec = skills.get(name)
            if rec is not None:
                if rec.state == "deprecated":
                    return {"status": "skipped", "reason": "deprecated", "name": name}
                rec.evidence = list(dict.fromkeys(rec.evidence + ([episode_id] if episode_id else [])))[-20:]
                rec.thoughts = list(dict.fromkeys(rec.thoughts + [str(t) for t in (impulse.get("thought_ids") or [])]))[-20:]
                rec.open_questions = list(dict.fromkeys(
                    rec.open_questions + [str(q) for q in (impulse.get("open_questions") or [])]))[-10:]
                rec.updated = _now()
                skills[name] = rec
                self._save(skills)
                return {"status": "merged", "name": name, "evidence": len(rec.evidence)}
            rec = SkillRecord(
                name=name, title=title[:200], description=description, body=body,
                state="candidate", source=str(impulse.get("source") or "impulse"),
                created=_now(), updated=_now(),
                evidence=[episode_id] if episode_id else [],
                thoughts=[str(t) for t in (impulse.get("thought_ids") or [])][-20:],
                open_questions=[str(q) for q in (impulse.get("open_questions") or [])][-10:],
            )
            # Сырой запрос/вопрос не становится навыком: только воспроизводимая процедура.
            quality = skill_quality_reason(title, description, body)
            if quality:
                return {"status": "skipped", "reason": "low_quality:" + quality, "name": name}
            skills[name] = rec
            self._save(skills)
        return {"status": "candidate", "name": name}

    def record_use(self, name: str, applied: bool = False, count_use: bool = True) -> dict:
        with self._lock:
            skills = self._load()
            rec = skills.get(name)
            if rec is None:
                return {"status": "unknown", "name": name}
            if count_use:
                rec.uses += 1
            if applied:
                rec.applies += 1
            if count_use or applied:
                rec.last_used = _now()
                skills[name] = rec
                self._save(skills)
        return {"status": "ok", "name": name, "uses": rec.uses, "applies": rec.applies}

    # ---------- сигналы ----------

    def signal(self, name: str, ok: bool, source: str = "user", note: str = "",
               episode_id: str = "", partial: bool = False) -> dict:
        """Подтверждение применения. Самооценка модели не учитывается.

        episode_id включает идемпотентность: один и тот же навык в одном эпизоде
        от одного источника не может повторно раздувать счётчики. partial — успех
        с половинным весом (не strong_success): частичный исход не равен полному.
        """
        weight = float(SOURCE_WEIGHT.get(source, 0.0))
        if weight <= 0:
            return {"status": "ignored_self_signal", "name": name,
                    "reason": "модель не может подтверждать собственный навык"}
        episode_id = str(episode_id or "").strip()
        with self._lock:
            skills = self._load()
            rec = skills.get(name)
            if rec is None:
                return {"status": "unknown", "name": name}
            if episode_id and any(
                    isinstance(row, dict) and row.get("episode_id") == episode_id
                    and row.get("source") == source for row in rec.signal_log):
                return {"status": "duplicate_signal", "name": name,
                        "episode_id": episode_id, "source": source}
            rec.runs += 1
            rec.updated = _now()
            rec.last_signal = rec.updated
            rec.last_source = source
            if ok:
                earned = weight * (0.5 if partial else 1.0)
                rec.success += earned
                if source in ("user", "tests") and not partial:
                    rec.strong_success += weight
                rec.streak_fail = 0
            else:
                rec.failure += weight
                rec.streak_fail += 1
            rec.reason = str(note)[:300] if not ok else ""
            if not ok and str(note).strip():
                rec.lessons = list(dict.fromkeys(rec.lessons + [str(note).strip()[:200]]))[-10:]
            row = {"ts": rec.updated, "source": source, "ok": bool(ok),
                   "partial": bool(partial and ok), "note": str(note)[:200]}
            if episode_id:
                row["episode_id"] = episode_id
            rec.signal_log = (rec.signal_log + [row])[-20:]
            skills[name] = rec
            self._save(skills)
        return {"status": "recorded", "name": name, "runs": rec.runs,
                "success_rate": _rate(rec), "streak_fail": rec.streak_fail,
                "partial": bool(partial and ok)}

    def detail(self, name: str) -> dict:
        """Подробная карточка навыка: запись, ворота, активные версии и сигналы."""
        rec = self._load().get(name)
        if rec is None:
            return {"status": "unknown", "name": name}
        out = rec.as_dict()
        out["status"] = "ok"
        out["gates"] = self.gates(rec)
        if rec.pending:
            view = self._pending_view(rec)
            out["pending_gates"] = self.gates(view)
            out["pending"] = {k: v for k, v in rec.pending.items() if k != "body"}
            out["pending"]["body_preview"] = str(rec.pending.get("body") or "")[:500]
        return out

    # ---------- ворота ----------

    def gates(self, rec: SkillRecord) -> dict:
        rate = _rate(rec)
        quality = skill_quality_reason(rec.title, rec.description, rec.body)
        checks = {
            "runs": (rec.runs >= int(self.cfg["min_runs"]), rec.runs, int(self.cfg["min_runs"])),
            "strong_success": (rec.strong_success >= float(self.cfg["min_strong"]),
                               rec.strong_success, float(self.cfg["min_strong"])),
            "success_rate": (rate >= float(self.cfg["min_rate"]), rate, float(self.cfg["min_rate"])),
            "fail_streak": (rec.streak_fail < 2, rec.streak_fail, "< 2"),
            "procedure": (not quality, quality or "ok", "воспроизводимые шаги"),
        }
        return {k: {"ok": bool(v[0]), "value": v[1], "need": v[2]} for k, v in checks.items()}

    def promote(self, name: str, eval_fn: Optional[Callable[[SkillRecord], dict]] = None) -> dict:
        """Продвинуть кандидата в active. Без прохождения всех ворот — отказ."""
        with self._lock:
            skills = self._load()
            rec = skills.get(name)
            if rec is None:
                return {"status": "unknown", "name": name}
            if rec.state == "active":
                return {"status": "already_active", "name": name}
            if rec.state == "deprecated":
                return {"status": "blocked", "name": name, "reason": "deprecated"}
            checks = self.gates(rec)
            blocked = [k for k, v in checks.items() if not v["ok"]]
            if blocked:
                return {"status": "blocked", "name": name, "failed": blocked, "gates": checks}
            try:
                ev = (eval_fn or history_eval)(rec)
            except Exception as exc:                     # noqa: BLE001 — гейт не должен ронять цикл
                return {"status": "blocked", "name": name, "reason": f"eval_error: {exc}"}
            margin = float(ev.get("margin") or 0.0)
            regressions = int(ev.get("regressions") or 0)
            rec.eval_margin = round(margin, 4)
            rec.eval_source = str(ev.get("source") or "custom")
            rec.eval_runs += 1
            if margin < float(self.cfg["min_margin"]) or regressions > 0:
                rec.reason = f"eval: margin={margin}, regressions={regressions}"
                skills[name] = rec
                self._save(skills)
                return {"status": "blocked", "name": name, "reason": rec.reason,
                        "eval": {"margin": margin, "regressions": regressions,
                                 "source": rec.eval_source}}
            if self.workspace is not None:
                try:
                    self.workspace.skill_write(name, rec.description, rec.body)
                    set_status = getattr(self.workspace, "set_skill_status", None)
                    if callable(set_status):
                        set_status(name, "active")
                except Exception as exc:                 # noqa: BLE001 — ошибка записи = не продвигаем
                    return {"status": "blocked", "name": name, "reason": f"workspace: {exc}"}
            rec.state = "active"
            rec.version += 1
            rec.updated = _now()
            rec.reason = ""
            skills[name] = rec
            self._save(skills)
            return {"status": "promoted", "name": name, "version": rec.version,
                    "eval": {"margin": margin, "regressions": regressions, "source": rec.eval_source},
                    "gates": checks}

    def demote(self, name: str, reason: str = "") -> dict:
        with self._lock:
            skills = self._load()
            rec = skills.get(name)
            if rec is None:
                return {"status": "unknown", "name": name}
            rec.state = "deprecated"
            rec.reason = str(reason or "понижен")[:300]
            rec.updated = _now()
            set_status = getattr(self.workspace, "set_skill_status", None) if self.workspace else None
            if callable(set_status):
                try:
                    set_status(name, "deprecated")
                except Exception:                        # noqa: BLE001 — реестр важнее файла
                    pass
            skills[name] = rec
            self._save(skills)
        return {"status": "deprecated", "name": name, "reason": rec.reason}

    def refresh_from_workspace(self, name: str) -> dict:
        """Подтянуть тело и описание из SKILL.md после ручной правки или отката.

        Реестр и файл расходились: skill_patch/rollback меняли файл, а ворота
        продолжали проверять старое тело.
        """
        if self.workspace is None:
            return {"status": "skipped", "reason": "no_workspace"}
        try:
            skill = self.workspace.skill_read(name)
        except Exception as exc:                     # noqa: BLE001 — нет файла = нечего синхронизировать
            return {"status": "skipped", "name": name, "reason": str(exc)}
        with self._lock:
            skills = self._load()
            rec = skills.get(name)
            if rec is None:
                return {"status": "unknown", "name": name}
            rec.body = skill["body"]
            rec.description = skill["description"][:300]
            rec.updated = _now()
            skills[name] = rec
            self._save(skills)
        return {"status": "synced", "name": name}

    def auto_review(self) -> List[dict]:
        """Понизить активные навыки с двумя провалами подряд или регрессией eval."""
        out = []
        for rec in self._load().values():
            if rec.state != "active":
                continue
            if rec.streak_fail >= 2:
                out.append(self.demote(rec.name, "два провала подряд"))
            elif rec.eval_margin is not None and rec.eval_margin < 0:
                out.append(self.demote(rec.name, "регрессия на eval"))
        return out

    # ---------- пересмотр и самоулучшение ----------

    def revise(self, name: str, body: str, description: str = "", reason: str = "") -> dict:
        """Предложить новую версию тела. Текущая версия продолжает работать.

        Новая версия проверяется только на применениях, которые пришли ПОСЛЕ пересмотра
        (счётчики запоминаются в ``pending.base``), и продвигается теми же воротами.
        """
        body = str(body or "").strip()[:12000]
        if len(body) < 20:
            return {"status": "rejected", "name": name, "reason": "body_too_short"}
        with self._lock:
            skills = self._load()
            rec = skills.get(name)
            if rec is None:
                return {"status": "unknown", "name": name}
            if rec.state == "deprecated":
                return {"status": "blocked", "name": name, "reason": "deprecated"}
            rec.pending = {
                "body": body,
                "description": (str(description).strip() or rec.description)[:300],
                "reason": str(reason or "").strip()[:300],
                "created": _now(),
                "lessons_seen": list(rec.lessons),
                "base": {"runs": rec.runs, "success": rec.success, "failure": rec.failure,
                         "strong_success": rec.strong_success},
            }
            rec.updated = _now()
            skills[name] = rec
            self._save(skills)
        return {"status": "revision_pending", "name": name, "since": rec.pending["created"],
                "lessons": len(rec.lessons)}

    def discard_pending(self, name: str) -> dict:
        with self._lock:
            skills = self._load()
            rec = skills.get(name)
            if rec is None:
                return {"status": "unknown", "name": name}
            rec.pending = None
            rec.updated = _now()
            skills[name] = rec
            self._save(skills)
        return {"status": "discarded", "name": name}

    @staticmethod
    def _pending_view(rec: SkillRecord) -> SkillRecord:
        """Счётчики только по применениям после пересмотра: ворота смотрят на новую версию."""
        base = dict((rec.pending or {}).get("base") or {})
        pending = rec.pending or {}
        return SkillRecord(
            name=rec.name,
            title=rec.title,
            description=pending.get("description") or rec.description,
            body=pending.get("body") or rec.body,
            runs=rec.runs - int(base.get("runs", 0)),
            success=rec.success - float(base.get("success", 0.0)),
            failure=rec.failure - float(base.get("failure", 0.0)),
            strong_success=rec.strong_success - float(base.get("strong_success", 0.0)),
            streak_fail=rec.streak_fail,
        )

    def promote_pending(self, name: str, eval_fn: Optional[Callable[[SkillRecord], dict]] = None) -> dict:
        """Продвинуть предложенную версию. До прохождения ворот активная версия не меняется."""
        with self._lock:
            skills = self._load()
            rec = skills.get(name)
            if rec is None:
                return {"status": "unknown", "name": name}
            if not rec.pending:
                return {"status": "no_pending", "name": name}
            if rec.state == "deprecated":
                return {"status": "blocked", "name": name, "reason": "deprecated"}
            view = self._pending_view(rec)
            checks = self.gates(view)
            blocked = [k for k, v in checks.items() if not v["ok"]]
            if blocked:
                return {"status": "waiting", "name": name, "failed": blocked, "gates": checks}
            try:
                ev = (eval_fn or history_eval)(view)
            except Exception as exc:                     # noqa: BLE001 — гейт не роняет цикл
                return {"status": "blocked", "name": name, "reason": f"eval_error: {exc}"}
            margin = float(ev.get("margin") or 0.0)
            regressions = int(ev.get("regressions") or 0)
            if margin < float(self.cfg["min_margin"]) or regressions > 0:
                return {"status": "blocked", "name": name,
                        "reason": f"eval: margin={margin}, regressions={regressions}",
                        "eval": {"margin": margin, "regressions": regressions}}
            new_body = rec.pending["body"]
            new_desc = rec.pending["description"]
            if self.workspace is not None:
                try:
                    self.workspace.skill_write(name, new_desc, new_body)
                    set_status = getattr(self.workspace, "set_skill_status", None)
                    if callable(set_status):
                        set_status(name, "active")
                except Exception as exc:                 # noqa: BLE001 — ошибка записи = не продвигаем
                    return {"status": "blocked", "name": name, "reason": f"workspace: {exc}"}
            rec.body = new_body
            rec.description = new_desc
            rec.state = "active"
            rec.version += 1
            rec.eval_margin = round(margin, 4)
            rec.eval_source = str(ev.get("source") or "custom")
            rec.eval_runs += 1
            rec.pending = None
            rec.reason = ""
            rec.updated = _now()
            skills[name] = rec
            self._save(skills)
            return {"status": "promoted_revision", "name": name, "version": rec.version,
                    "eval": {"margin": margin, "regressions": regressions, "source": rec.eval_source}}

    def cycle(self, impulses: Iterable[dict] = (), eval_fn: Optional[Callable[[SkillRecord], dict]] = None) -> dict:
        """Один виток самоулучшения. Каждый шаг идёт через те же ворота, модель сама себя не подтверждает:

        1. импульсы → кандидаты (только свежие `skill_candidate`);
        2. кандидаты с пройденными воротами → active;
        3. предложенные версии с пройденными воротами → active;
        4. активные навыки с двумя провалами подряд → deprecated.
        Виток ничего не публикует сверх того, что уже прошло ворота.
        """
        report = {"observed": [], "promoted": [], "revisions": [], "waiting": [], "demoted": []}
        for imp in impulses:
            if isinstance(imp, dict) and imp.get("kind") == "skill_candidate":
                report["observed"].append(self.observe(imp))
        for rec in list(self._load().values()):
            if rec.state == "candidate" and not rec.pending:
                res = self.promote(rec.name, eval_fn)
                if res.get("status") == "promoted":
                    report["promoted"].append(rec.name)
            if rec.pending:
                res = self.promote_pending(rec.name, eval_fn)
                if res.get("status") == "promoted_revision":
                    report["revisions"].append(rec.name)
                elif res.get("status") == "waiting":
                    report["waiting"].append(rec.name)
        report["demoted"] = [r for r in self.auto_review() if r.get("status") == "deprecated"]
        return report

    # ---------- сводка ----------

    def list(self, state: Optional[str] = None) -> List[dict]:
        items = [r.as_dict() for r in self._load().values()]
        if state:
            items = [r for r in items if r["state"] == state]
        items.sort(key=lambda r: (r["state"] != "active", -r["uses"], r["name"]))
        return items

    def summary(self) -> dict:
        items = self._load()
        return {
            "uid": self.uid,
            "total": len(items),
            "states": {s: sum(1 for r in items.values() if r.state == s) for s in SKILL_STATES},
            "active": [{"name": r.name, "version": r.version, "uses": r.uses,
                        "applies": r.applies, "last_used": r.last_used,
                        "last_signal": r.last_signal, "last_source": r.last_source,
                        "success_rate": _rate(r), "eval": r.eval_margin,
                        "pending_revision": bool(r.pending), "lessons": len(r.lessons),
                        "pending": ({"created": r.pending.get("created", ""),
                                     "reason": r.pending.get("reason", ""),
                                     "lessons_seen": len(r.pending.get("lessons_seen") or [])}
                                    if r.pending else None)}
                       for r in items.values() if r.state == "active"],
            "candidates": [{"name": r.name, "runs": r.runs, "strong": r.strong_success,
                            "uses": r.uses, "applies": r.applies,
                            "last_signal": r.last_signal, "last_source": r.last_source,
                            "success_rate": _rate(r), "gates": self.gates(r)}
                           for r in items.values() if r.state == "candidate"],
        }
