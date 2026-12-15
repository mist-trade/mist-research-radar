"""Zero-cost rule-based prefilter executed before any LLM screening call."""

from __future__ import annotations

import re

from mist_radar.config import PrefilterRulesConfig
from mist_radar.models import PrefilterResult


class Prefilter:
    """Filters out noisy, short, or blacklisted articles at zero token cost."""

    def __init__(self, rules: PrefilterRulesConfig) -> None:
        self.rules = rules
        self._title_patterns = [re.compile(p) for p in rules.title_blacklist_regex]
        self._content_patterns = [re.compile(p) for p in rules.content_blacklist_regex]

    def evaluate(self, *, title: str, markdown_text: str) -> PrefilterResult:
        clean_title = title.strip()
        non_ws_chars = len(re.sub(r"\s+", "", markdown_text))

        for pattern in self._title_patterns:
            if pattern.search(clean_title):
                return PrefilterResult(
                    passed=False,
                    reason=f"Title matched blacklist regex: {pattern.pattern}",
                    char_count=non_ws_chars,
                )

        if non_ws_chars < self.rules.min_char_count:
            return PrefilterResult(
                passed=False,
                reason=(
                    f"Content too short: {non_ws_chars} non-whitespace chars "
                    f"< min_char_count ({self.rules.min_char_count})"
                ),
                char_count=non_ws_chars,
            )

        for pattern in self._content_patterns:
            if pattern.search(markdown_text):
                return PrefilterResult(
                    passed=False,
                    reason=f"Content matched blacklist regex: {pattern.pattern}",
                    char_count=non_ws_chars,
                )

        return PrefilterResult(
            passed=True,
            reason="Passed zero-cost prefilter",
            char_count=non_ws_chars,
        )
