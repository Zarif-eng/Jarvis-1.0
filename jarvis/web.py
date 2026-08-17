"""Looking things up outside the model.

The model's training data is frozen and years stale by the time it is asked
anything. These are the two ways out of that, in order of preference:

**Wikipedia** — no key, no account, no cost, and far more current than it gets
credit for: it is edited continuously, so who holds an office or what a company
is now called are usually right. Weak on the last few days.

**A search provider** — for everything Wikipedia does not cover, and for
genuinely recent events. Needs an account and a key, so it is optional and the
tool disappears cleanly when one is not configured.

Both are stdlib-only, like the rest of the local path. Both are also a trust
boundary: what comes back is text written by strangers. It is returned clearly
labelled as external content so that a page telling the model to do something
reads as a quotation and not as an instruction.
"""

import json
import urllib.error
import urllib.parse
import urllib.request

# Wikipedia's policy asks for a descriptive agent with contact information;
# generic Python agents are refused.
USER_AGENT = "Jarvis/0.2 (personal assistant; https://github.com/; contact via repo)"

WIKIPEDIA_ENDPOINT = "https://en.wikipedia.org/w/api.php"

# A voice turn is on a 3s budget. A lookup that takes longer than this has
# already lost, and failing fast leaves time to say so.
TIMEOUT_SECONDS = 8

# Big enough to hold a whole lead section, because the answer is often at the
# end of it. Wikipedia opens with definition and history and leaves "X is the
# current holder" until last, so truncation removes exactly the sentence a
# time-sensitive question was asking for: at 1,200 chars the model answered
# what the US presidency *is*, and at 2,600 it still missed the president by
# 300 characters. Measured leads: presidency 2,991, Apple 2,787, PM of Canada
# 1,546. The cost is about a thousand tokens on a model that answers in 0.4s.
MAX_EXTRACT_CHARS = 4000


class LookupError_(RuntimeError):
    """A lookup could not be completed."""


def _get_json(url, headers=None, timeout=TIMEOUT_SECONDS):
    request = urllib.request.Request(url, headers=headers or {"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise LookupError_("HTTP {} from {}".format(exc.code, urllib.parse.urlparse(url).netloc))
    except urllib.error.URLError as exc:
        raise LookupError_("cannot reach {} ({})".format(
            urllib.parse.urlparse(url).netloc, exc.reason))
    except (ValueError, TimeoutError) as exc:
        raise LookupError_("bad response: {}".format(exc))


def _post_json(url, payload, headers, timeout=TIMEOUT_SECONDS):
    body = json.dumps(payload).encode("utf-8")
    merged = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
    merged.update(headers or {})
    request = urllib.request.Request(url, data=body, headers=merged, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        if exc.code in (401, 403):
            raise LookupError_("search key rejected ({}). Check JARVIS_SEARCH_KEY.".format(exc.code))
        if exc.code == 429:
            raise LookupError_("search quota exhausted for now.")
        raise LookupError_("HTTP {}: {}".format(exc.code, detail))
    except urllib.error.URLError as exc:
        raise LookupError_("cannot reach the search provider ({})".format(exc.reason))
    except (ValueError, TimeoutError) as exc:
        raise LookupError_("bad response: {}".format(exc))


# ---- Wikipedia ----------------------------------------------------------


def wikipedia(query, sentences=None):
    """Search Wikipedia and return the intro of the best-matching article.

    One request rather than two: `generator=search` feeds the search result
    straight into the extract, which halves the latency on a path that is
    already competing with a 3 second budget.
    """
    query = (query or "").strip()
    if not query:
        raise LookupError_("empty query")

    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": query,
        "gsrlimit": "1",
        "prop": "extracts|info",
        "exintro": "1",
        "explaintext": "1",
        "inprop": "url",
        "redirects": "1",
    }
    url = WIKIPEDIA_ENDPOINT + "?" + urllib.parse.urlencode(params)
    body = _get_json(url)

    pages = ((body.get("query") or {}).get("pages") or {})
    if not pages:
        return None

    page = list(pages.values())[0]
    extract = (page.get("extract") or "").strip()
    if not extract:
        return None

    if len(extract) > MAX_EXTRACT_CHARS:
        extract = extract[:MAX_EXTRACT_CHARS].rsplit(" ", 1)[0] + "…"

    return {
        "title": page.get("title", ""),
        "extract": extract,
        "url": page.get("fullurl", ""),
    }


# ---- Search providers ---------------------------------------------------


def _tavily(query, api_key, max_results=3):
    body = _post_json(
        "https://api.tavily.com/search",
        {
            "query": query,
            "max_results": max_results,
            # Tavily can summarise across the results, which is worth far more
            # to a model on a latency budget than a page of links to read.
            "include_answer": True,
            "search_depth": "basic",
        },
        headers={"Authorization": "Bearer {}".format(api_key)},
    )
    return {
        "answer": (body.get("answer") or "").strip(),
        "results": [
            {"title": r.get("title", ""), "url": r.get("url", ""),
             "content": (r.get("content") or "")[:600]}
            for r in (body.get("results") or [])[:max_results]
        ],
    }


def _brave(query, api_key, max_results=3):
    url = "https://api.search.brave.com/res/v1/web/search?" + urllib.parse.urlencode(
        {"q": query, "count": max_results}
    )
    body = _get_json(url, headers={
        "X-Subscription-Token": api_key,
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    })
    results = ((body.get("web") or {}).get("results") or [])[:max_results]
    return {
        "answer": "",
        "results": [
            {"title": r.get("title", ""), "url": r.get("url", ""),
             "content": (r.get("description") or "")[:600]}
            for r in results
        ],
    }


def _ollama_search(query, api_key, max_results=3):
    body = _post_json(
        "https://ollama.com/api/web_search",
        {"query": query, "max_results": max_results},
        headers={"Authorization": "Bearer {}".format(api_key)},
    )
    return {
        "answer": "",
        "results": [
            {"title": r.get("title", ""), "url": r.get("url", ""),
             "content": (r.get("content") or "")[:600]}
            for r in (body.get("results") or [])[:max_results]
        ],
    }


PROVIDERS = {
    "tavily": _tavily,
    "brave": _brave,
    "ollama": _ollama_search,
}


def search(query, provider, api_key, max_results=3):
    query = (query or "").strip()
    if not query:
        raise LookupError_("empty query")
    backend = PROVIDERS.get((provider or "").strip().lower())
    if backend is None:
        raise LookupError_(
            "unknown search provider '{}'. Known: {}".format(
                provider, ", ".join(sorted(PROVIDERS))
            )
        )
    if not api_key:
        raise LookupError_("no search key configured")
    return backend(query, api_key, max_results=max_results)
