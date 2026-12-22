"""Shared Claude client for the live agents.

Mock mode needs nothing installed. Live mode needs the `anthropic` package and credentials:
an `ant auth login` sign-in or ANTHROPIC_API_KEY, resolved by the SDK itself. The key is
never read, stored or logged by this app.

Every call is traced with tokens, an estimated cost and latency. If a call fails, the agent
falls back to its rules and the trace says so, so a case never stalls on the API."""
import json, os, time

import store

MODEL = os.environ.get("EG_MODEL", "claude-opus-5-5")
MODE = "mock"
WHY_MOCK = "started in mock mode"
_client = None
_anthropic = None

# $ per million tokens (input, output), for the cost estimates in traces.
PRICES = {"claude-opus-5-5": (4.00, 20.00), "claude-sonnet-5-5": (2.00, 10.00), "claude-haiku-5-5": (0.10, 0.50)}
CACHE_READ = 0.05  # cache reads cost 5% of the input price on these models
SEARCH_COST = 0.01  # $10 per 1,000 web searches
# models that take the server-side refusal fallback (a declined request is re-run on another model)
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5", "claude-fable-5-1", "claude-fable-5-2"}
WEB_SEARCH = {"type": "web_search_20260318", "name": "web_search", "max_uses": 4}


class LiveError(Exception):
    pass


def enable_live():
    """Switch to live mode if the SDK is installed and the credentials work. Returns (ok, reason)."""
    global MODE, _client, _anthropic, WHY_MOCK
    try:
        import anthropic
    except ImportError:
        WHY_MOCK = "the anthropic package isn't installed (pip install -r requirements.txt)"
        return False, WHY_MOCK
    try:
        client = anthropic.Anthropic()  # ANTHROPIC_API_KEY, or an `ant auth login` profile
        client.models.retrieve(MODEL)   # free; proves the credentials work before we rely on them
    except anthropic.AuthenticationError:
        WHY_MOCK = "credentials were rejected (run `ant auth login` again, or check ANTHROPIC_API_KEY)"
    except anthropic.NotFoundError:
        WHY_MOCK = f"model {MODEL} isn't available to these credentials"
    except anthropic.APIConnectionError:
        WHY_MOCK = "couldn't reach the Anthropic API (offline?)"
    except anthropic.APIStatusError as e:
        WHY_MOCK = f"API error {e.status_code} while checking credentials"
    except Exception as e:  # the SDK raises a plain error when it finds no credentials at all
        WHY_MOCK = "no credentials found (run `ant auth login` or set ANTHROPIC_API_KEY)" \
            if "auth" in str(e).lower() or "api_key" in str(e).lower() else f"{type(e).__name__}: {e}"
    else:
        _client, _anthropic, MODE = client, anthropic, "live"
        return True, f"using {MODEL}"
    return False, WHY_MOCK


def is_live():
    return MODE == "live"


def _cost(model, u, searches=0):
    p_in, p_out = PRICES.get(model, PRICES["claude-opus-5-5"])
    cw = getattr(u, "cache_creation_input_tokens", 0) or 0
    cr = getattr(u, "cache_read_input_tokens", 0) or 0
    return (u.input_tokens * p_in + cw * p_in * 1.25 + cr * p_in * CACHE_READ + u.output_tokens * p_out) / 1e6 \
        + searches * SEARCH_COST


def _create(**kw):
    if MODEL in FALLBACK_MODELS:
        return _client.beta.messages.create(model=MODEL, betas=["server-side-fallback-2026-07-01"],
                                            fallbacks="default", **kw)
    return _client.messages.create(model=MODEL, **kw)


def _send(scope, agent, purpose, **kw):
    t0 = time.time()
    a = _anthropic
    try:
        resp = _create(**kw)
    except a.AuthenticationError:
        err = "sign-in expired or key rejected (run `ant auth login` again)"
    except a.PermissionDeniedError:
        err = "credentials lack permission"
    except a.RateLimitError:
        err = "rate limited (after retries)"
    except a.BadRequestError as e:
        err = "out of credit" if "credit balance" in str(e.message) else f"bad request: {e.message}"
    except a.APIStatusError as e:
        err = f"API error {e.status_code}: {e.message}"
    except a.APIConnectionError:
        err = "network error"
    else:
        searches = getattr(getattr(resp.usage, "server_tool_use", None), "web_search_requests", 0) or 0
        store.trace(scope, "claude", "call", {
            "for": agent, "purpose": purpose, "model": resp.model, "stop": resp.stop_reason,
            "input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens,
            "searches": searches, "cost_usd": round(_cost(MODEL, resp.usage, searches), 5),
            "ms": int((time.time() - t0) * 1000), "request_id": getattr(resp, "_request_id", None)}, mode="live")
        if resp.stop_reason == "refusal":
            raise LiveError("Claude declined the request")
        if resp.stop_reason == "max_tokens":
            raise LiveError("response cut off at max_tokens")
        return resp
    store.trace(scope, "claude", "call failed", {"for": agent, "purpose": purpose, "error": err,
                                                 "ms": int((time.time() - t0) * 1000)}, mode="live")
    raise LiveError(err)


def call_json(scope, agent, purpose, system, user, schema, effort="low", max_tokens=16000):
    """A structured-output call: the reply is guaranteed to match `schema`."""
    resp = _send(scope, agent, purpose, max_tokens=max_tokens, system=system,
                 messages=[{"role": "user", "content": user}],
                 output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}})
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if text is None:
        raise LiveError("no text in response")
    return json.loads(text)


def call_web_research(scope, agent, purpose, system, user, effort="medium", max_turns=4, max_searches=4):
    """A call with web search. Returns (notes text, set of URLs the search actually returned)."""
    messages = [{"role": "user", "content": user}]
    texts, urls = [], set()
    for _ in range(max_turns):
        resp = _send(scope, agent, purpose, max_tokens=16000, system=system, messages=messages,
                     tools=[dict(WEB_SEARCH, max_uses=max_searches)], output_config={"effort": effort})
        for b in resp.content:
            if b.type == "web_search_tool_result" and isinstance(b.content, list):
                urls.update(r.url for r in b.content if getattr(r, "url", None))
            elif b.type == "text":
                texts.append(b.text)
        if resp.stop_reason != "pause_turn":
            break
        messages.append({"role": "assistant", "content": resp.content})  # let the server-side loop continue
    return "\n".join(texts).strip(), urls


def fell_back(scope, agent, what, err):
    store.trace(scope, agent, f"live {what} failed, used rules instead", {"error": str(err)}, mode="live")


def spend():
    """Estimated live spend so far, from the trace log."""
    calls = [t for t in store.traces(limit=10 ** 6) if t["agent"] == "claude" and t["event"] == "call"]
    return {"calls": len(calls), "usd": round(sum(t["detail"].get("cost_usd", 0) for t in calls), 4)}
