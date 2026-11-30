# -*- coding: utf-8 -*-
"""CLI self-development слоя.

Примеры:
  python -m pulsenet.selfdev summary --uid u1
  python -m pulsenet.selfdev signal --uid u1 --skill deploy-check --ok --source user
  python -m pulsenet.selfdev promote --uid u1 --skill deploy-check
  python -m pulsenet.selfdev review --uid u1
  python -m pulsenet.selfdev demo
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from .consensus import Sample, decide
from .episodes import EpisodeStore
from .skills import SkillLedger


def _root(value: str = "") -> str:
    return (value or os.environ.get("AGENT_WORKSPACE_DIR")
            or os.environ.get("PULSENET_DATA_DIR") or "data_unified")


def _print(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))


def _ledger(args) -> SkillLedger:
    from ..workspace import Workspace
    root = _root(args.root)
    return SkillLedger(root, args.uid, Workspace(root), _cfg())


def _cfg() -> dict:
    return {
        "min_runs": int(os.environ.get("PULSENET_SKILL_MIN_RUNS", "3")),
        "min_rate": float(os.environ.get("PULSENET_SKILL_MIN_RATE", "0.8")),
        "min_strong": float(os.environ.get("PULSENET_SKILL_MIN_STRONG", "1.0")),
        "min_margin": float(os.environ.get("PULSENET_SKILL_MIN_MARGIN", "0.0")),
    }


def cmd_summary(args) -> int:
    root = _root(args.root)
    _print({"episodes": EpisodeStore(root, args.uid).stats(),
            "skills": SkillLedger(root, args.uid, None, _cfg()).summary()})
    return 0


def cmd_episodes(args) -> int:
    items = EpisodeStore(_root(args.root), args.uid).recent(args.limit)
    _print([e.as_dict() for e in items])
    return 0


def cmd_signal(args) -> int:
    out = {}
    if args.episode:
        out["episode"] = EpisodeStore(_root(args.root), args.uid).add_signal(
            args.episode, args.source, 1.0 if args.ok else -1.0, args.note)
    if args.skill:
        out["skill"] = _ledger(args).signal(args.skill, bool(args.ok), args.source, args.note)
    _print(out or {"status": "nothing_to_do"})
    return 0


def cmd_promote(args) -> int:
    ledger = _ledger(args)
    if args.eval_margin is None:
        result = ledger.promote(args.skill)
    else:
        margin = float(args.eval_margin)

        def _eval(_rec):
            return {"margin": margin, "regressions": 0, "source": "custom"}

        result = ledger.promote(args.skill, _eval)
    _print(result)
    return 0 if result.get("status") == "promoted" else 1


def cmd_demote(args) -> int:
    _print(_ledger(args).demote(args.skill, args.reason))
    return 0


def cmd_review(args) -> int:
    _print(_ledger(args).auto_review())
    return 0


def cmd_demo(args) -> int:
    """Показать математику на синтетике: корреляция, верификатор, кап самооценки."""
    correlated = [Sample("a", "Порт nginx 8443, проверить конфиг и перезапустить", 0),
                  Sample("b", "Порт nginx 8443, перезапустить после проверки конфига", 1),
                  Sample("c", "Порт nginx 8443, проверить конфиг и перезапустить", 2)]
    diverse = [Sample("a", "Порт nginx 8443, проверить конфиг", 0),
               Sample("b", "Порт 443, сертификат истёк — сначала продлить", 1),
               Sample("c", "Порт 8443, но конфиг в другом файле", 2)]
    out = {
        "correlated": decide("какой порт?", correlated).as_dict(),
        "diverse": decide("какой порт?", diverse,
                          scores=[0.4, 0.9, 0.5], self_opinion=1.0).as_dict(),
    }
    _print(out)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m pulsenet.selfdev",
                                description="Эпизоды, навыки (S) и консенсус (M3)")
    p.add_argument("--root", default="", help="каталог данных (по умолчанию data_unified)")
    p.add_argument("--uid", default="", help="пользователь: u1, owner, ...")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("summary", help="сводка эпизодов и навыков")
    s.set_defaults(func=cmd_summary)

    s = sub.add_parser("episodes", help="последние эпизоды")
    s.add_argument("--limit", type=int, default=10)
    s.set_defaults(func=cmd_episodes)

    s = sub.add_parser("signal", help="внешний сигнал по эпизоду и/или навыку")
    s.add_argument("--episode", default="")
    s.add_argument("--skill", default="")
    s.add_argument("--ok", action="store_true")
    s.add_argument("--fail", dest="ok", action="store_false")
    s.set_defaults(ok=True)
    s.add_argument("--source", default="user", choices=["user", "tests", "tools", "env", "model"])
    s.add_argument("--note", default="")
    s.set_defaults(func=cmd_signal)

    s = sub.add_parser("promote", help="продвинуть навык после ворот")
    s.add_argument("--skill", required=True)
    s.add_argument("--eval-margin", type=float, default=None)
    s.set_defaults(func=cmd_promote)

    s = sub.add_parser("demote", help="понизить навык")
    s.add_argument("--skill", required=True)
    s.add_argument("--reason", default="")
    s.set_defaults(func=cmd_demote)

    s = sub.add_parser("review", help="авто-понижение провалившихся навыков")
    s.set_defaults(func=cmd_review)

    s = sub.add_parser("demo", help="демонстрация консенсуса на синтетике")
    s.set_defaults(func=cmd_demo)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
