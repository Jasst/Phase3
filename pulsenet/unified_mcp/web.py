# -*- coding: utf-8 -*-
"""Поиск и чтение страниц.

Порядок бэкендов — SEARCH_BACKENDS_ORDER (по умолчанию searxng,ddg): побеждает первый бэкенд,
который вернул результаты. Общий лимит времени — SEARCH_TIME_BUDGET секунд.
  searxng — свой SearXNG (SEARXNG_URL, например http://127.0.0.1:8080), нужен формат json в settings.yml
  ddg     — DuckDuckGo HTML, без ключей, на случай если SearXNG не поднят
Если задан BLOCKCOIN_PATH и его deep_search импортируется — используется он (полнее, но тяжелее).
web_fetch защищён от SSRF: только http(s), запрет приватных/служебных адресов, редиректы
проверяются по одному адресу на каждом хопе и ограничены числом хопов.
"""
from __future__ import annotations

import asyncio
import html
import ipaddress
import json
import os
import re
import socket
import sys
from collections import OrderedDict
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx

MAX_FETCH_BYTES = 1_000_000
MAX_REDIRECTS = 5
MAX_LINKS = 200
_TTL_DEFAULT = 600.0

# Кэш успешных ответов: повторный вопрос в чате или MCP не ходит в поисковик заново.
# OrderedDict + move_to_end = LRU (раньше вытеснялась самая старая запись, даже если её читали).
_CACHE: "OrderedDict[str, tuple]" = OrderedDict()
_CACHE_MAX = 512


def _cache_ttl() -> float:
    try:
        return float(os.getenv("WEB_CACHE_TTL", str(_TTL_DEFAULT)))
    except ValueError:
        return _TTL_DEFAULT


def _cache_get(key: str):
    import time
    hit = _CACHE.get(key)
    if hit is None:
        return None
    stored_at, value = hit
    if time.time() - stored_at > _cache_ttl():
        _CACHE.pop(key, None)
        return None
    _CACHE.move_to_end(key)
    return value


def _cache_put(key: str, value) -> None:
    import time
    if key in _CACHE:
        _CACHE.move_to_end(key)
    _CACHE[key] = (time.time(), value)
    while len(_CACHE) > _CACHE_MAX:
        _CACHE.popitem(last=False)


def clear_cache() -> None:
    _CACHE.clear()


_DDG = "https://html.duckduckgo.com/html/"
_DDG_FRESHNESS = {"day": "d", "week": "w", "month": "m", "year": "y"}
_FRESHNESS = {"day": "day", "week": "week", "month": "month", "year": "year"}
_LANGUAGE_DEFAULT = lambda: (os.getenv("SEARCH_LANGUAGE", "ru") or "ru").strip()  # noqa: E731


def _opt(options: Optional[dict], key: str, default=None):
    if not isinstance(options, dict):
        return default
    value = options.get(key, default)
    return default if value is None else value


def _augment_query(query: str, options: Optional[dict]) -> str:
    """site: / -site: понимают и SearXNG (через движки), и DuckDuckGo."""
    q = (query or "").strip()
    for domain in _opt(options, "site", []) or []:
        d = str(domain or "").strip()
        if d:
            q += f" site:{d}"
    for domain in _opt(options, "exclude_domains", []) or []:
        d = str(domain or "").strip()
        if d:
            q += f" -site:{d}"
    return q


_deep_search = None
_deep_search_loaded = False


def _load_blockcoin_search():
    global _deep_search, _deep_search_loaded
    if _deep_search_loaded:
        return _deep_search
    _deep_search_loaded = True
    path = os.getenv("BLOCKCOIN_PATH", "").strip()
    if not path:
        return None
    sys.path.insert(0, path)
    try:
        from GCN.web_search import deep_search  # type: ignore
        _deep_search = deep_search
    except Exception:  # зависимости blockcoin могут быть не установлены — тогда fallback
        _deep_search = None
    return _deep_search


def is_public_address(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified):
            return False
    return True


def check_url(url: str) -> Optional[str]:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return "разрешены только http(s) адреса"
    if not is_public_address(p.hostname):
        return "адрес не публичный или не резолвится"
    return None


# ---------- DuckDuckGo ----------

def parse_ddg_html(page: str, max_results: int, include_snippet: bool = False) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    if not include_snippet:
        for m in re.finditer(r'<a[^>]+class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S):
            href, title = m.group(1), re.sub(r"<[^>]+>", "", m.group(2))
            if href.startswith("//"):
                href = "https:" + href
            q = parse_qs(urlparse(href).query).get("uddg")
            url = unquote(q[0]) if q else href
            out.append({"title": html.unescape(title).strip(), "url": url})
            if len(out) >= max_results:
                break
        return out
    snippets = []
    for m in re.finditer(r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>', page, re.S):
        snippets.append(html.unescape(re.sub(r"<[^>]+>", " ", m.group(1))).strip())
    idx = 0
    for m in re.finditer(r'<a[^>]+class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S):
        href, title = m.group(1), re.sub(r"<[^>]+>", "", m.group(2))
        if href.startswith("//"):
            href = "https:" + href
        q = parse_qs(urlparse(href).query).get("uddg")
        url = unquote(q[0]) if q else href
        snippet = snippets[idx] if idx < len(snippets) else ""
        idx += 1
        out.append({"title": html.unescape(title).strip(), "url": url, "snippet": snippet})
        if len(out) >= max_results:
            break
    return out


def html_to_text(page: str, limit: int = 20000) -> str:
    page = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", page)
    text = html.unescape(re.sub(r"<[^>]+>", " ", page))
    return re.sub(r"\s+", " ", text).strip()[:limit]


# ---------- Извлечение основного текста / markdown / ссылок ----------

_BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
               "section", "article", "main", "pre", "blockquote", "ul", "ol", "table",
               "td", "th", "dd", "dt", "figcaption", "hr"}
_SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "aside", "form",
              "button", "template", "iframe", "select", "option", "title"}


def _clean_text(parts: List[str]) -> str:
    text = "".join(parts).replace("\r", "\n")
    out: List[str] = []
    blank = False
    for raw in text.split("\n"):
        line = " ".join(raw.split())
        if line:
            out.append(line)
            blank = False
        elif out and not blank:
            out.append("")
            blank = True
    while out and not out[-1]:
        out.pop()
    return "\n".join(out)


class _HtmlExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._in_title = False
        self._skip = 0
        self._main = 0
        self._body: List[str] = []
        self._main_parts: List[str] = []
        self.links: List[dict] = []
        self._link: Optional[Tuple[str, List[str]]] = None

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = True
        if tag in _SKIP_TAGS:
            self._skip += 1
            return
        if self._skip:
            return
        if tag in ("main", "article"):
            self._main += 1
        if tag == "a":
            href = dict(attrs).get("href")
            if href and not href.startswith(("javascript:", "mailto:", "#")):
                self._link = (href, [])
        if tag in _BLOCK_TAGS:
            self._add("\n")

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        if tag in _SKIP_TAGS:
            if self._skip:
                self._skip -= 1
            return
        if self._skip:
            return
        if tag == "a" and self._link is not None:
            href, parts = self._link
            text = " ".join(" ".join(parts).split())
            if text and len(self.links) < MAX_LINKS:
                self.links.append({"url": href, "text": text[:200]})
            self._link = None
        if tag in ("main", "article") and self._main > 0:
            self._main -= 1
        if tag in _BLOCK_TAGS:
            self._add("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if self._skip:
            return
        if self._link is not None:
            self._link[1].append(data)
        self._add(data)

    def _add(self, text: str) -> None:
        self._body.append(text)
        if self._main:
            self._main_parts.append(text)


def extract_html(page: str, base_url: str = "") -> Dict[str, Any]:
    parser = _HtmlExtractor()
    try:
        parser.feed(page or "")
        parser.close()
    except Exception:  # noqa: BLE001 — битая разметка не должна ронять чтение
        pass
    body = _clean_text(parser._body)
    main = _clean_text(parser._main_parts)
    text = main if main else body
    links = []
    for item in parser.links:
        links.append({"url": urljoin(base_url, item["url"]) if base_url else item["url"],
                      "text": item["text"]})
    return {"title": " ".join(parser.title.split()), "text": text, "links": links}


class _MarkdownParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self._skip = 0
        self._link: Optional[Tuple[str, List[str]]] = None

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip += 1
            return
        if self._skip:
            return
        if re.fullmatch(r"h[1-6]", tag):
            self.parts.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in ("p", "div", "br", "tr", "section", "article", "blockquote", "pre"):
            self.parts.append("\n")
        elif tag == "a":
            href = dict(attrs).get("href")
            if href and not href.startswith(("javascript:", "mailto:", "#")):
                self._link = (href, [])
                self.parts.append("[")

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            if self._skip:
                self._skip -= 1
            return
        if self._skip:
            return
        if tag == "a" and self._link is not None:
            href, parts = self._link
            label = " ".join(" ".join(parts).split())
            self.parts.append(f"]({href})" if label else f"]({href})")
            self._link = None
        elif tag in ("p", "div", "tr", "section", "article", "blockquote", "pre"):
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._link is not None:
            self._link[1].append(data)
        self.parts.append(data)


def html_to_markdown(page: str, base_url: str = "") -> str:
    parser = _MarkdownParser()
    try:
        parser.feed(page or "")
        parser.close()
    except Exception:  # noqa: BLE001
        return html_to_text(page)
    text = _clean_text(parser.parts)
    if base_url:
        # относительные ссылки в markdown приводим к абсолютным
        text = re.sub(r"\]\(([^)]+)\)",
                      lambda m: "](" + urljoin(base_url, m.group(1)) + ")",
                      text)
    return text


# ---------- Поиск ----------

def backends_order() -> List[str]:
    raw = os.getenv("SEARCH_BACKENDS_ORDER", "searxng,ddg")
    names = [n.strip().lower() for n in raw.split(",") if n.strip()]
    return [n for n in names if n in ("searxng", "ddg")] or ["searxng", "ddg"]


def _trim_results(out: List[Dict[str, str]], max_results: int, snippet_chars: int) -> List[Dict[str, str]]:
    trimmed = []
    for item in out[:max_results]:
        row = {"title": item.get("title", ""), "url": item.get("url", ""),
               "snippet": (item.get("snippet", "") or "")[:snippet_chars]}
        trimmed.append(row)
    return trimmed


async def search_searxng(query: str, max_results: int = 5,
                         options: Optional[dict] = None) -> List[Dict[str, str]]:
    base = os.getenv("SEARXNG_URL", "").strip().rstrip("/")
    if not base:
        return []
    language = str(_opt(options, "language", "") or _LANGUAGE_DEFAULT()).strip() or "ru"
    safesearch = _opt(options, "safesearch", True)
    params: Dict[str, Any] = {
        "q": _augment_query(query, options),
        "format": "json",
        "language": language,
        "safesearch": "0" if safesearch is False else "1",
    }
    freshness = str(_opt(options, "freshness", "") or "").strip().lower()
    if freshness in _FRESHNESS:
        params["time_range"] = _FRESHNESS[freshness]
    categories = str(_opt(options, "categories", "") or "").strip()
    if categories:
        params["categories"] = categories
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(f"{base}/search", params=params)
        if r.status_code != 200:
            # 403 обычно значит: в settings.yml SearXNG не включён формат json
            raise RuntimeError(f"SearXNG вернул {r.status_code} (проверьте search.formats: [html, json])")
        data = r.json()
    out = []
    for item in data.get("results", []):
        url = item.get("url")
        if url:
            out.append({"title": item.get("title", ""), "url": url,
                        "snippet": item.get("content", "") or ""})
    return _trim_results(out, max_results, int(_opt(options, "snippet_chars", 300)))


async def search_ddg_one(query: str, max_results: int = 5,
                         options: Optional[dict] = None) -> List[Dict[str, str]]:
    data = {"q": _augment_query(query, options)}
    freshness = str(_opt(options, "freshness", "") or "").strip().lower()
    if freshness in _DDG_FRESHNESS:
        data["df"] = _DDG_FRESHNESS[freshness]
    async with httpx.AsyncClient(timeout=15, follow_redirects=False,
                                 headers={"User-Agent": "Mozilla/5.0 (pulsenet-unified)"}) as client:
        r = await client.post(_DDG, data=data)
        parsed = parse_ddg_html(r.text, max_results, include_snippet=True)
        return _trim_results(parsed, max_results, int(_opt(options, "snippet_chars", 300)))


_ONE = {"searxng": search_searxng, "ddg": search_ddg_one}


async def search_one_query(query: str, max_results: int,
                           options: Optional[dict] = None) -> Dict[str, Any]:
    """Пробует бэкенды по порядку; первый непустой результат побеждает. Ошибки бэкенда не роняют цепочку."""
    budget = float(os.getenv("SEARCH_TIME_BUDGET", "15"))
    tried, errors = [], []

    async def _call(name: str):
        fn = _ONE[name]
        if options is None:
            return await fn(query, max_results)
        try:
            return await fn(query, max_results, options)
        except TypeError:
            # Совместимость с тестовыми/внешними обёртками старой сигнатуры (query, max_results)
            return await fn(query, max_results)

    async def chain():
        for name in backends_order():
            tried.append(name)
            try:
                res = await _call(name)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {exc}")
                continue
            if res:
                return name, res
        return None, []

    try:
        name, res = await asyncio.wait_for(chain(), timeout=budget)
    except asyncio.TimeoutError:
        return {"backend": None, "sources": [], "tried": tried, "errors": errors + ["превышен SEARCH_TIME_BUDGET"]}
    return {"backend": name, "sources": res, "tried": tried, "errors": errors}


def _normalize_options(options: Optional[dict]) -> dict:
    o = dict(options or {})
    freshness = str(o.get("freshness", "") or "").strip().lower()
    o["freshness"] = freshness if freshness in _FRESHNESS else ""
    o["language"] = str(o.get("language", "") or "").strip()
    o["site"] = [str(x).strip() for x in (o.get("site") or []) if str(x).strip()]
    o["exclude_domains"] = [str(x).strip() for x in (o.get("exclude_domains") or []) if str(x).strip()]
    o["safesearch"] = bool(o.get("safesearch", True))
    o["categories"] = str(o.get("categories", "") or "").strip()
    try:
        o["snippet_chars"] = max(60, min(2000, int(o.get("snippet_chars", 300))))
    except (TypeError, ValueError):
        o["snippet_chars"] = 300
    return o


async def search(queries: List[str], max_results: int = 5,
                 options: Optional[dict] = None) -> Dict[str, Any]:
    queries = [q.strip() for q in queries if q and q.strip()][:4]
    if not queries:
        return {"status": "error", "message": "нужен хотя бы один запрос"}
    raw_options = options
    opts = _normalize_options(options)
    key = "search|" + str(max_results) + "|" + json.dumps(opts, ensure_ascii=False, sort_keys=True) + "|" + "|".join(queries)
    cached = _cache_get(key)
    if cached is not None:
        return {**cached, "cached": True}
    # Совместимость с тестовыми/внешними обёртками старой сигнатуры (queries, max_results).
    if raw_options is None:
        result = await _search_uncached(queries, max_results)
    else:
        try:
            result = await _search_uncached(queries, max_results, opts)
        except TypeError:
            result = await _search_uncached(queries, max_results)
    if result.get("status") == "ok":
        _cache_put(key, result)
    return result


async def _search_uncached(queries: List[str], max_results: int,
                           options: Optional[dict] = None) -> Dict[str, Any]:
    opts = _normalize_options(options)
    ds = _load_blockcoin_search()
    if ds is not None:
        results = []
        for q in queries:
            try:
                results.append(await ds(q, max_results=max_results))
            except Exception as exc:  # noqa: BLE001
                results.append({"search_performed": False, "message": str(exc)})
        sources, parts, groups = [], [], []
        for q, data in zip(queries, results):
            if data.get("search_performed"):
                srcs = data.get("sources", [])
                sources.extend(srcs)
                groups.append({"query": q, "backend": "blockcoin", "items": srcs, "errors": []})
                if data.get("context"):
                    parts.append(f"[{q}]\n{data['context']}")
        return {"status": "ok" if sources or parts else "no_results", "backend": "blockcoin",
                "queries": queries, "sources": sources, "results": groups,
                "context": "\n\n".join(parts)}
    results = await asyncio.gather(*[search_one_query(q, max_results, options) for q in queries])
    seen, sources, backends, errors, groups = set(), [], [], [], []
    for q, r in zip(queries, results):
        backends.append({"query": q, "backend": r["backend"], "tried": r["tried"]})
        errors += r["errors"]
        group_items, group_urls = [], set()
        for s_ in r["sources"]:
            item = dict(s_)
            if item["url"] not in group_urls:
                group_urls.add(item["url"])
                group_items.append(item)
            if item["url"] not in seen:
                seen.add(item["url"])
                sources.append(item)
        groups.append({"query": q, "backend": r["backend"], "tried": r["tried"],
                       "items": group_items, "errors": r["errors"]})
    return {"status": "ok" if sources else "no_results", "backends": backends, "errors": errors,
            "queries": queries, "sources": sources[:max_results * len(queries)], "results": groups}


# ---------- Чтение страниц ----------

def _decode_body(body: bytes, content_type: str) -> str:
    if not body:
        return ""
    enc = None
    m = re.search(r"charset\s*=\s*['\"]?([\w.-]+)", content_type or "", re.I)
    if m:
        enc = m.group(1)
    if not enc:
        head = body[:4096].decode("ascii", "ignore")
        m = re.search(r"<meta[^>]+charset\s*=\s*['\"]?([\w.-]+)", head, re.I)
        if m:
            enc = m.group(1)
    if not enc:
        try:
            import charset_normalizer  # type: ignore
            best = charset_normalizer.from_bytes(body).best()
            if best is not None and getattr(best, "encoding", None):
                enc = best.encoding
        except Exception:  # noqa: BLE001 — необязательная зависимость
            enc = None
    if enc:
        try:
            return body.decode(enc, errors="replace")
        except (LookupError, UnicodeError):
            pass
    return body.decode("utf-8", errors="replace")


async def _http_get(url: str, max_redirects: int = MAX_REDIRECTS,
                    timeout: float = 15.0) -> Tuple[Optional[dict], Optional[dict]]:
    """GET с ручной обработкой редиректов: каждый хоп снова проходит check_url (SSRF)."""
    seen = set()
    current = url
    headers = {"User-Agent": "Mozilla/5.0 (pulsenet-unified)"}
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, headers=headers) as client:
        for hop in range(max_redirects + 1):
            err = check_url(current)
            if err:
                return None, {"status": "error", "message": err, "url": current}
            if current in seen:
                return None, {"status": "error", "message": "цикл редиректов", "url": current}
            seen.add(current)
            try:
                async with client.stream("GET", current) as r:
                    if 300 <= r.status_code < 400 and r.headers.get("location"):
                        if hop >= max_redirects:
                            return None, {"status": "error", "message": "слишком много редиректов",
                                          "url": current}
                        current = urljoin(current, r.headers.get("location", ""))
                        continue
                    body = bytearray()
                    truncated_bytes = False
                    async for chunk in r.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_FETCH_BYTES:
                            truncated_bytes = True
                            break
                    return {
                        "body": bytes(body[:MAX_FETCH_BYTES]),
                        "headers": dict(r.headers),
                        "status_code": r.status_code,
                        "final_url": current,
                        "redirects": hop,
                        "truncated_bytes": truncated_bytes,
                    }, None
            except httpx.HTTPError as exc:
                return None, {"status": "error", "message": str(exc), "url": current}
    return None, {"status": "error", "message": "не удалось выполнить запрос", "url": url}


def _extract_pdf(body: bytes) -> str:
    try:
        import io
        from pypdf import PdfReader  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("PDF: установите pypdf или откройте страницу в браузере") from exc
    try:
        reader = PdfReader(io.BytesIO(body))
        pages = [(p.extract_text() or "") for p in reader.pages[:20]]
        return "\n\n".join(t for t in pages if t.strip())
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"PDF не удалось прочитать: {exc}") from exc


def _is_text_type(ctype: str) -> bool:
    if not ctype:
        return True
    return any(k in ctype for k in ("text/", "json", "xml", "javascript", "x-www-form-urlencoded"))


async def fetch(url: str, max_chars: int = 8000, start: int = 0, fmt: str = "text",
                include_links: bool = False) -> Dict[str, Any]:
    err = check_url(url)
    if err:
        return {"status": "error", "message": err}
    fmt = (fmt or "text").strip().lower()
    if fmt not in ("text", "markdown", "links"):
        return {"status": "error", "message": "format: text | markdown | links"}
    try:
        start = max(0, int(start or 0))
        max_chars = max(200, min(200_000, int(max_chars or 8000)))
    except (TypeError, ValueError):
        return {"status": "error", "message": "max_chars и start должны быть целыми числами"}
    key = f"fetch|{max_chars}|{start}|{fmt}|{int(bool(include_links))}|{url}"
    cached = _cache_get(key)
    if cached is not None:
        return {**cached, "cached": True}
    result = await _fetch_uncached(url, max_chars=max_chars, start=start, fmt=fmt,
                                   include_links=bool(include_links))
    if result.get("status") == "ok":
        _cache_put(key, result)
    return result


async def _fetch_uncached(url: str, max_chars: int = 8000, start: int = 0,
                          fmt: str = "text", include_links: bool = False) -> Dict[str, Any]:
    meta, err = await _http_get(url)
    if err:
        return err
    assert meta is not None
    status_code = meta["status_code"]
    final_url = meta["final_url"]
    headers = meta["headers"]
    body = meta["body"]
    ctype = (headers.get("content-type") or "").lower()
    if status_code >= 400:
        return {"status": "error", "message": f"HTTP {status_code}", "url": url,
                "final_url": final_url, "status_code": status_code}
    title = ""
    links: List[dict] = []
    text = ""
    if "pdf" in ctype or body[:5] == b"%PDF-":
        try:
            text = _extract_pdf(body)
        except RuntimeError as exc:
            return {"status": "error", "message": str(exc), "url": url, "final_url": final_url}
    else:
        if not _is_text_type(ctype) and b"<html" not in body[:1000].lower():
            return {"status": "error", "message": f"неретекстовый content-type: {ctype or 'unknown'}",
                    "url": url, "final_url": final_url, "content_type": ctype}
        decoded = _decode_body(body, ctype)
        lowered = decoded[:1000].lower()
        is_html = "html" in ctype or "<html" in lowered or "<!doctype html" in lowered
        if is_html:
            extracted = extract_html(decoded, base_url=final_url)
            title = extracted["title"]
            links = extracted["links"]
            if fmt == "markdown":
                text = html_to_markdown(decoded, base_url=final_url)
            elif fmt == "links":
                text = "\n".join(f"{l['text']} — {l['url']}" for l in links if l["url"])
            else:
                text = extracted["text"] or html_to_text(decoded)
        else:
            text = decoded
            if fmt == "links":
                text = ""
    total = len(text)
    chunk = text[start:start + max_chars]
    end = start + len(chunk)
    truncated = end < total
    result: Dict[str, Any] = {
        "status": "ok",
        "url": url,
        "final_url": final_url,
        "status_code": status_code,
        "content_type": ctype,
        "title": title,
        "format": fmt,
        "text": chunk,
        "chars_total": total,
        "truncated": truncated,
        "next_offset": end if truncated else None,
        "redirects": meta["redirects"],
    }
    if include_links or fmt == "links":
        result["links"] = links
    if meta.get("truncated_bytes"):
        result["bytes_truncated"] = True
    return result


async def read_pages(query: str, max_sources: int = 3, max_chars: int = 4000,
                     options: Optional[dict] = None) -> Dict[str, Any]:
    """Композитный инструмент: поиск + чтение верхних страниц за один вызов."""
    max_sources = max(1, min(5, int(max_sources or 3)))
    max_chars = max(500, min(20_000, int(max_chars or 4000)))
    opts = _normalize_options(options)
    sr = await search([query], max_results=max_sources, options=opts)
    sources = sr.get("sources") or []
    if not sources:
        return {"status": sr.get("status", "no_results"), "query": query,
                "sources": [], "pages": [], "errors": sr.get("errors", [])}

    async def one(src: dict) -> dict:
        f = await fetch(src.get("url", ""), max_chars=max_chars, fmt="text", include_links=False)
        return {
            "url": src.get("url", ""),
            "title": src.get("title", ""),
            "snippet": src.get("snippet", ""),
            "status": f.get("status"),
            "text": f.get("text", ""),
            "truncated": f.get("truncated", False),
            "error": f.get("message") if f.get("status") == "error" else None,
        }

    pages = await asyncio.gather(*[one(s) for s in sources[:max_sources]])
    ok = any(p.get("status") == "ok" for p in pages)
    return {"status": "ok" if ok else "error", "query": query, "sources": sources[:max_sources],
            "pages": pages, "errors": sr.get("errors", [])}
