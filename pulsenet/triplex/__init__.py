# -*- coding: utf-8 -*-
"""ТРИПЛЕКСИЯ-ГИБРИД: память агента (журнал фактов, документы, индексы, retrieval, MCP)."""
from .docstore import DocStore
from .encoder import CachedEncoder, HashEncoder, OpenAIEmbedder, default_prefixes
from .extract import ExtractionError, extract_facts, locate_evidence, make_extractor, openai_chat_caller, parse_extraction
from .journal import ConflictError, Fact, FactJournal, InvariantError
from .memory import TriplexMemory

__all__ = ["CachedEncoder", "ConflictError", "DocStore", "ExtractionError", "Fact", "FactJournal", "HashEncoder",
           "default_prefixes", "extract_facts",
           "InvariantError", "OpenAIEmbedder", "TriplexMemory", "locate_evidence", "make_extractor",
           "openai_chat_caller", "parse_extraction"]
