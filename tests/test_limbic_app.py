# -*- coding: utf-8 -*-
"""Сквозной путь: сообщение → аффект → мысль → фокус → голос → обратная связь аффекта."""
import os

from pulsenet.app import App


def _app(tmp_path):
    env = {"LLM_BACKEND": "lmstudio", "TRIPLEX_EXTRACT": "0", "TRIPLEX_MEMORY": "1",
           "PULSENET_VOICE_LLM": "0", "PULSENET_LIMBIC": "1"}
    return App(env, data_dir=str(tmp_path))


def _seed(app):
    text = "Алиса работает в Lab. Lab находится в Москве."

    def extractor(_t):
        return {"entities": [], "facts": [
            {"s": "Алиса", "r": "работает в", "o": "Lab", "evidence": "Алиса работает в Lab", "conf": 1.0},
            {"s": "Lab", "r": "находится в", "o": "Москве", "evidence": "Lab находится в Москве", "conf": 1.0},
        ]}

    return app.memory.ingest(text, extractor=extractor)


def test_user_message_changes_affect_and_persists(tmp_path):
    app = _app(tmp_path)
    before = app.limbic_for("u1").current().valence
    app._limbic_user("u1", "спасибо, отлично!")
    assert app.limbic_for("u1").current().valence > before
    assert os.path.isfile(os.path.join(app.workspace.root, "affect", "u1.json"))


def test_disabled_limbic_does_not_move(tmp_path):
    app = _app(tmp_path)
    app.env["PULSENET_LIMBIC"] = "0"
    before = app.limbic_for("u2").current().valence
    app._limbic_user("u2", "спасибо, отлично!")
    assert app.limbic_for("u2").current().valence == before


def test_speak_thought_returns_focus_affect_tone_and_associations(tmp_path):
    app = _app(tmp_path)
    _seed(app)
    out = app.speak_thought("Алиса", goal="где работает", scope="web:u1", k=8, steps=3)
    assert out["ready"] is True and out["status"] in {"template", "llm"}
    assert isinstance(out["focus"], dict) and "winner" in out["focus"]
    assert out["tone"]["style"] in {"осторожно", "уверенно", "спокойно"}
    assert isinstance(out["associations"], list)
    assert set(out["affect"]) >= {"valence", "arousal", "certainty", "curiosity"}


def test_unrelated_question_is_not_spoken_and_raises_curiosity(tmp_path):
    app = _app(tmp_path)
    _seed(app)
    base = app.limbic_for("u3").current().curiosity
    out = app.speak_thought("несуществующая тема зззз", scope="web:u3", k=4, steps=2)
    assert out["status"] == "insufficient" and out["ready"] is False
    assert "связи с вопросом" in out["reason"]
    assert app.limbic_for("u3").current().curiosity > base
