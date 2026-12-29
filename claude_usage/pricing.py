"""API list prices in USD per million tokens (checked 28 December 2026).

On a subscription these are not what you pay. They give an "API equivalent"
cost, and serve as the weighting for estimates between official readings.
"""

import functools

# model prefix: (input, output, cache read). Cache writes are 1.25x input for
# the 5-minute cache and 2x input for the 1-hour cache.
PRICES = {
    "claude-fable-5-2": (8, 40, 0.20),
    "claude-mythos-5-2": (8, 40, 0.20),
    "claude-fable-5-1": (10, 50, 0.25),
    "claude-mythos-5-1": (10, 50, 0.25),
    "claude-fable-5": (10, 50, 1.00),
    "claude-mythos-5": (10, 50, 1.00),
    "claude-opus-5-6": (4, 20, 0.20),
    "claude-opus-5-5": (4, 20, 0.20),
    "claude-opus-5": (5, 25, 0.50),
    "claude-opus-4-8": (5, 25, 0.50),
    "claude-opus-4-7": (5, 25, 0.50),
    "claude-opus-4-6": (5, 25, 0.50),
    "claude-opus-4-5": (5, 25, 0.50),
    "claude-sonnet-5-6": (2, 10, 0.10),
    "claude-sonnet-5-5": (2, 10, 0.10),
    "claude-sonnet-5": (2, 10, 0.20),
    "claude-sonnet-4-6": (3, 15, 0.30),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-haiku-4-5": (1, 5, 0.10),
}
HAIKU_55_LONG = (0.50, 2.50, 0.05)  # prompts over 100K tokens
WEB_SEARCH_USD = 0.01
FAST_MULTIPLIER = 2


def rates(model, prompt_tokens=0):
    """Return ((input, output, cache_read), known) for a model id. An unknown model has no price
    (zeros, and known is False): a guess from its family would look like a fact."""
    return _rates(model, prompt_tokens > 100_000)


@functools.lru_cache(maxsize=256)
def _rates(model, long):
    for name in sorted(PRICES, key=len, reverse=True):
        # Allow dated ids (claude-haiku-4-5-20251001) but not newer minor
        # versions (claude-opus-5-9 must not be priced as claude-opus-5).
        rest = model[len(name):]
        if model.startswith(name) and (not rest or (rest[0] in "-@[" and (rest[0] == "[" or len(rest) > 8))):
            if name == "claude-haiku-5-5" and long:
                return HAIKU_55_LONG, True
            return PRICES[name], True
    return (0, 0, 0), False


def cost(model, inp, out, cache_read, write_5m, write_1h, web_searches=0, fast=False):
    (pi, po, pr), _ = rates(model, inp + cache_read + write_5m + write_1h)
    tokens = inp * pi + out * po + cache_read * pr + write_5m * pi * 1.25 + write_1h * pi * 2
    return tokens / 1e6 * (FAST_MULTIPLIER if fast else 1) + web_searches * WEB_SEARCH_USD


def cache_savings(model, cache_read, write_5m, write_1h, inp=0):
    """What caching saved compared with sending the same tokens uncached."""
    (pi, _, pr), _known = rates(model, inp + cache_read + write_5m + write_1h)
    return (cache_read * (pi - pr) - write_5m * pi * 0.25 - write_1h * pi) / 1e6


def context_window(model):
    return 200_000 if model.startswith("claude-haiku-4-5") else 1_000_000
