from __future__ import annotations

import math
import re
from typing import Any

from .models import ModelChoice

try:
    import tiktoken
except Exception:  # pragma: no cover
    tiktoken = None


APPROXIMATE_TOKEN_COUNT = tiktoken is None
_ENCODING = None


def _get_encoding():
    global APPROXIMATE_TOKEN_COUNT, _ENCODING
    if tiktoken is None:
        return None
    if _ENCODING is not None:
        return _ENCODING
    try:
        _ENCODING = tiktoken.get_encoding("cl100k_base")
        return _ENCODING
    except Exception:
        APPROXIMATE_TOKEN_COUNT = True
        return None


def _fallback_count(text: str) -> int:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    non_cjk = len(text) - cjk
    return max(1, cjk + math.ceil(non_cjk / 4))


def _encode_text(encoding: Any, text: str) -> list[int]:
    # Model markers in a source file are literal data, not tokenizer controls.
    return getattr(encoding, "encode_ordinary", encoding.encode)(text)


def count_tokens(text: str) -> int:
    if not text:
        return 0
    encoding = _get_encoding()
    if encoding is None:
        return _fallback_count(text)
    return len(_encode_text(encoding, text))


def estimate_tokens(text: str) -> int:
    return count_tokens(text)


def _approximate_chunks(text: str, limit: int, overlap: int) -> list[str]:
    # Match _fallback_count: one CJK character or four other characters
    # per approximate token. Index characters, not an assumed fixed width.
    chunks = []
    start = 0
    while start < len(text):
        end = start
        units = 0
        while end < len(text):
            cost = 4 if "\u4e00" <= text[end] <= "\u9fff" else 1
            if units + cost > 4 * limit:
                break
            units += cost
            end += 1
        chunks.append(text[start:end])
        if end == len(text):
            break
        start = end
        remaining = 4 * overlap
        while start and remaining:
            cost = 4 if "\u4e00" <= text[start - 1] <= "\u9fff" else 1
            if cost > remaining:
                break
            remaining -= cost
            start -= 1
    return chunks


def split_text_by_tokens(text: str, max_tokens: int, overlap_tokens: int = 500) -> list[str]:
    if any(isinstance(x, bool) or not isinstance(x, int) for x in (max_tokens, overlap_tokens)):
        raise TypeError("max_tokens and overlap_tokens must be integers")
    if max_tokens <= 0 or overlap_tokens < 0:
        raise ValueError("max_tokens must be positive and overlap_tokens nonnegative")
    if not text:
        return []
    overlap = min(overlap_tokens, max_tokens // 2)
    encoding = _get_encoding()
    if encoding is None:
        return _approximate_chunks(text, max_tokens, overlap)
    tokens = _encode_text(encoding, text)
    if len(tokens) <= max_tokens:
        return [text]
    chunks = []
    start = previous_end = 0
    while start < len(tokens):
        end = min(len(tokens), start + max_tokens)
        # A UTF-8 code point can straddle several tokens. Shrink a broken
        # tail or trim overlap, never drop an unseen character.
        while end > previous_end:
            try:
                piece = encoding.decode(tokens[start:end], errors="strict")
                break
            except UnicodeDecodeError as exc:
                if exc.start == 0 and start < previous_end:
                    start += 1
                    end = min(len(tokens), start + max_tokens)
                else:
                    end -= 1
        else:
            if start < previous_end:
                start = previous_end
                continue
            raise ValueError("max_tokens cannot fit one Unicode character")
        chunks.append(piece)
        if end == len(tokens):
            break
        previous_end = end
        start = max(start + 1, end - overlap)
    return chunks


def get_model_context_limit(model_choice: ModelChoice | str, settings: Any) -> int:
    choice = ModelChoice(model_choice)
    return settings.flash_context_tokens if choice is ModelChoice.FLASH else settings.pro_context_tokens


def get_internal_input_budget(model_choice: ModelChoice | str, mode: str, settings: Any) -> int:
    choice = ModelChoice(model_choice)
    if mode == "no-compress":
        return settings.no_compress_internal_input_tokens
    if mode == "careful-review":
        return settings.careful_internal_input_tokens
    if choice is ModelChoice.FLASH:
        return settings.flash_internal_input_tokens
    return settings.pro_internal_input_tokens


def reserve_output_tokens(context_limit: int, output_tokens: int, safety_margin_tokens: int) -> int:
    return max(0, context_limit - output_tokens - safety_margin_tokens)


def clamp_input_budget(
    requested_budget: int,
    model_context_limit: int,
    output_tokens: int,
    safety_margin_tokens: int,
) -> int:
    available = reserve_output_tokens(model_context_limit, output_tokens, safety_margin_tokens)
    return min(requested_budget, available)
