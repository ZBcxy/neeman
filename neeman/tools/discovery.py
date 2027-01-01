"""Capability discovery and ranking for registered tools.

Discovery is deterministic and local: it does not call a model. It combines
declarative capability/tag metadata with tool names, descriptions and
parameter names, applies safety/lifecycle filters, and returns explainable
matches that can drive tool selection or user-facing catalogs.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Iterable

from neeman.tools.base import ToolDefinition, normalize_tool_labels
from neeman.tools.lifecycle import (
    ToolLifecycleManager,
    ToolLifecycleRecord,
    ToolLifecycleState,
)
from neeman.tools.registry import ToolRegistry


RISK_ORDER = {
    "low": 1,
    "medium": 2,
    "high": 3,
    "critical": 4,
}
_LIFECYCLE_ORDER = {
    ToolLifecycleState.ACTIVE: 0,
    ToolLifecycleState.DEPRECATED: 1,
    ToolLifecycleState.DISABLED: 2,
}
_TOKEN_PATTERN = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_CJK_PATTERN = re.compile(r"^[\u4e00-\u9fff]+$")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "can",
        "do",
        "does",
        "for",
        "how",
        "i",
        "in",
        "is",
        "it",
        "me",
        "my",
        "of",
        "on",
        "or",
        "please",
        "that",
        "the",
        "this",
        "to",
        "use",
        "using",
        "what",
        "with",
        "you",
        "帮",
        "帮我",
        "请",
        "一下",
        "如何",
        "怎么",
        "可以",
        "需要",
        "我",
        "的",
        "了",
        "吗",
    }
)


def _tokenize(value: str) -> list[str]:
    if not isinstance(value, str):
        return []
    text = _CAMEL_BOUNDARY.sub(" ", value).lower()
    tokens: list[str] = []
    for piece in _TOKEN_PATTERN.findall(text):
        if _CJK_PATTERN.match(piece):
            if len(piece) <= 4:
                tokens.append(piece)
            else:
                tokens.extend(
                    piece[index:index + 2]
                    for index in range(len(piece) - 1)
                )
            if len(piece) == 1:
                tokens.append(piece)
        else:
            tokens.append(piece)
    return tokens


def _query_terms(query: str) -> list[str]:
    terms: list[str] = []
    for token in _tokenize(query):
        if token in _STOPWORDS:
            continue
        if token not in terms:
            terms.append(token)
    return terms


def _normalize_required_labels(
    values: Iterable[str] | str | None,
    field_name: str,
) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, str):
        raw_values: tuple[Any, ...] = (values,)
    elif isinstance(values, (list, tuple, set, frozenset)):
        raw_values = tuple(values)
    else:
        raise TypeError(f"{field_name} must be a string or iterable of strings.")
    normalized: list[str] = []
    for item in raw_values:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(
                f"{field_name} must contain only non-empty strings."
            )
        label = item.strip().lower()
        if len(label) > 64:
            raise ValueError(
                f"{field_name} entries cannot exceed 64 characters."
            )
        if label not in normalized:
            normalized.append(label)
    return tuple(normalized)


def _normalize_risk_ceiling(risk_ceiling: str | None) -> str | None:
    if risk_ceiling is None:
        return None
    if not isinstance(risk_ceiling, str) or not risk_ceiling.strip():
        raise ValueError("risk_ceiling must be one of low/medium/high/critical or None.")
    normalized = risk_ceiling.strip().lower()
    if normalized not in RISK_ORDER:
        raise ValueError(
            f"risk_ceiling must be one of {sorted(RISK_ORDER)} or None."
        )
    return normalized


@dataclass(frozen=True)
class CapabilityMatch:
    """One explainable capability discovery result."""

    tool: ToolDefinition
    score: float
    matched_capabilities: tuple[str, ...]
    matched_terms: tuple[str, ...]
    lifecycle_state: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.tool.name,
            "version": self.tool.version,
            "description": self.tool.description,
            "risk_level": self.tool.risk_level,
            "capabilities": list(self.tool.capabilities),
            "tags": list(self.tool.tags),
            "lifecycle_state": self.lifecycle_state,
            "score": self.score,
            "matched_capabilities": list(self.matched_capabilities),
            "matched_terms": list(self.matched_terms),
        }


@dataclass(frozen=True)
class _ToolView:
    tool: ToolDefinition
    state: ToolLifecycleState
    name_tokens: frozenset[str]
    description_tokens: frozenset[str]
    capability_tokens: tuple[tuple[str, frozenset[str]], ...]
    tag_tokens: tuple[tuple[str, frozenset[str]], ...]
    parameter_tokens: frozenset[str]

    @property
    def capabilities(self) -> tuple[str, ...]:
        return self.capability_tokens_names()

    def capability_tokens_names(self) -> tuple[str, ...]:
        return tuple(cap for cap, _ in self.capability_tokens)


def _property_names(parameters: dict[str, Any]) -> list[str]:
    properties = parameters.get("properties")
    if not isinstance(properties, dict):
        return []
    return [str(name) for name in properties]


def _build_view(
    tool: ToolDefinition,
    state: ToolLifecycleState,
) -> _ToolView:
    name_tokens = frozenset(_tokenize(tool.name.replace("_", " ")))
    description_tokens = frozenset(_tokenize(tool.description))
    capability_tokens = tuple(
        (cap, frozenset(_tokenize(cap)))
        for cap in normalize_tool_labels(tool.capabilities, "capabilities")
    )
    tag_tokens = tuple(
        (tag, frozenset(_tokenize(tag)))
        for tag in normalize_tool_labels(tool.tags, "tags")
    )
    parameter_tokens = frozenset(
        token
        for name in _property_names(tool.parameters)
        for token in _tokenize(name.replace("_", " "))
    )
    return _ToolView(
        tool=tool,
        state=state,
        name_tokens=name_tokens,
        description_tokens=description_tokens,
        capability_tokens=capability_tokens,
        tag_tokens=tag_tokens,
        parameter_tokens=parameter_tokens,
    )


class CapabilityDiscovery:
    """Discover, filter and rank registered tools by capability metadata."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        lifecycle_manager: ToolLifecycleManager | None = None,
    ) -> None:
        if not isinstance(registry, ToolRegistry):
            raise TypeError("registry must be a ToolRegistry instance.")
        if lifecycle_manager is not None and not isinstance(
            lifecycle_manager,
            ToolLifecycleManager,
        ):
            raise TypeError(
                "lifecycle_manager must be a ToolLifecycleManager or None."
            )
        if (
            lifecycle_manager is not None
            and lifecycle_manager.registry is not registry
        ):
            raise ValueError(
                "lifecycle_manager must use the same ToolRegistry as discovery."
            )
        self.registry = registry
        self.lifecycle_manager = lifecycle_manager

    def discover(
        self,
        query: str = "",
        *,
        required_capabilities: Iterable[str] | str | None = None,
        required_tags: Iterable[str] | str | None = None,
        risk_ceiling: str | None = None,
        include_deprecated: bool = True,
        include_disabled: bool = False,
        include_denied: bool = False,
        limit: int = 10,
        min_score: float = 0.0,
    ) -> list[CapabilityMatch]:
        if not isinstance(query, str):
            raise TypeError("query must be a string.")
        if not isinstance(include_deprecated, bool):
            raise TypeError("include_deprecated must be a boolean.")
        if not isinstance(include_disabled, bool):
            raise TypeError("include_disabled must be a boolean.")
        if not isinstance(include_denied, bool):
            raise TypeError("include_denied must be a boolean.")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        if (
            isinstance(min_score, bool)
            or not isinstance(min_score, (int, float))
            or not math.isfinite(min_score)
            or min_score < 0
        ):
            raise ValueError("min_score must be a non-negative finite number.")
        normalized_caps = _normalize_required_labels(
            required_capabilities, "required_capabilities"
        )
        normalized_tags = _normalize_required_labels(
            required_tags, "required_tags"
        )
        ceiling = _normalize_risk_ceiling(risk_ceiling)

        query_text = query.strip()
        terms = _query_terms(query_text)
        has_criteria = bool(query_text or normalized_caps or normalized_tags)
        matches: list[CapabilityMatch] = []
        for view in self._candidate_views(include_disabled=include_disabled):
            if (
                view.state == ToolLifecycleState.DEPRECATED
                and not include_deprecated
            ):
                continue
            if not include_denied and view.tool.declared_permission == "deny":
                continue
            if ceiling is not None:
                risk = view.tool.risk_level
                if risk not in RISK_ORDER:
                    continue
                if RISK_ORDER[risk] > RISK_ORDER[ceiling]:
                    continue
            required_match_caps: list[str] = []
            if normalized_caps:
                failed = False
                for requirement in normalized_caps:
                    matched = self._match_capability(requirement, view)
                    if matched is None:
                        failed = True
                        break
                    if matched not in required_match_caps:
                        required_match_caps.append(matched)
                if failed:
                    continue
            tool_tags = {tag for tag, _ in view.tag_tokens}
            if normalized_tags and not set(normalized_tags).issubset(tool_tags):
                continue
            score, matched_caps, matched_terms = self._score(
                view,
                query_text=query_text,
                terms=terms,
                required_caps=normalized_caps,
                required_tags=normalized_tags,
                required_match_caps=required_match_caps,
            )
            if has_criteria and score <= 0:
                continue
            if score < min_score:
                continue
            matches.append(
                CapabilityMatch(
                    tool=view.tool,
                    score=round(score, 4),
                    matched_capabilities=tuple(matched_caps),
                    matched_terms=tuple(matched_terms),
                    lifecycle_state=view.state.value,
                )
            )
        matches.sort(
            key=lambda item: (
                -item.score,
                _LIFECYCLE_ORDER.get(
                    ToolLifecycleState(item.lifecycle_state), 99
                ),
                RISK_ORDER.get(item.tool.risk_level, 99),
                item.tool.name,
            )
        )
        return matches[:limit]

    def discover_tools(
        self,
        query: str = "",
        **kwargs: Any,
    ) -> list[ToolDefinition]:
        return [
            match.tool
            for match in self.discover(query, **kwargs)
        ]

    def list_capabilities(
        self,
        *,
        include_deprecated: bool = True,
        include_disabled: bool = False,
        include_denied: bool = False,
    ) -> dict[str, list[str]]:
        if not isinstance(include_deprecated, bool):
            raise TypeError("include_deprecated must be a boolean.")
        if not isinstance(include_disabled, bool):
            raise TypeError("include_disabled must be a boolean.")
        if not isinstance(include_denied, bool):
            raise TypeError("include_denied must be a boolean.")
        catalog: dict[str, list[str]] = {}
        for view in self._candidate_views(include_disabled=include_disabled):
            if (
                view.state == ToolLifecycleState.DEPRECATED
                and not include_deprecated
            ):
                continue
            if not include_denied and view.tool.declared_permission == "deny":
                continue
            for capability, _tokens in view.capability_tokens:
                names = catalog.setdefault(capability, [])
                if view.tool.name not in names:
                    names.append(view.tool.name)
        return {
            capability: sorted(names)
            for capability, names in sorted(catalog.items())
        }

    def catalog(
        self,
        *,
        include_deprecated: bool = True,
        include_disabled: bool = False,
        include_denied: bool = False,
    ) -> list[dict[str, Any]]:
        if not isinstance(include_deprecated, bool):
            raise TypeError("include_deprecated must be a boolean.")
        if not isinstance(include_disabled, bool):
            raise TypeError("include_disabled must be a boolean.")
        if not isinstance(include_denied, bool):
            raise TypeError("include_denied must be a boolean.")
        views: list[_ToolView] = []
        for view in self._candidate_views(include_disabled=include_disabled):
            if (
                view.state == ToolLifecycleState.DEPRECATED
                and not include_deprecated
            ):
                continue
            if not include_denied and view.tool.declared_permission == "deny":
                continue
            views.append(view)
        views.sort(key=lambda view: view.tool.name)
        return [
            {
                "name": view.tool.name,
                "version": view.tool.version,
                "description": view.tool.description,
                "risk_level": view.tool.risk_level,
                "declared_permission": view.tool.declared_permission,
                "side_effects": list(view.tool.side_effects),
                "timeout_seconds": view.tool.timeout_seconds,
                "idempotent": view.tool.idempotent,
                "concurrency_safe": view.tool.concurrency_safe,
                "requires_process_isolation": view.tool.requires_process_isolation,
                "requires_os_sandbox": view.tool.requires_os_sandbox,
                "requires_workspace": view.tool.requires_workspace,
                "capabilities": list(view.tool.capabilities),
                "tags": list(view.tool.tags),
                "lifecycle_state": view.state.value,
            }
            for view in views
        ]

    def _candidate_views(self, *, include_disabled: bool) -> list[_ToolView]:
        states: dict[str, ToolLifecycleState] = {}
        tools_by_name = {
            tool.name: tool for tool in self.registry.list_tools()
        }
        if self.lifecycle_manager is not None:
            for record in self.lifecycle_manager.list_records():
                states[record.name] = record.state
                if (
                    include_disabled
                    and record.state == ToolLifecycleState.DISABLED
                    and record.name not in tools_by_name
                    and record.tool is not None
                ):
                    tools_by_name[record.name] = record.tool
        views: list[_ToolView] = []
        for name, tool in tools_by_name.items():
            state = states.get(name, ToolLifecycleState.ACTIVE)
            if state == ToolLifecycleState.RETIRED:
                continue
            if state == ToolLifecycleState.DISABLED and not include_disabled:
                continue
            views.append(_build_view(tool, state))
        return views

    @staticmethod
    def _match_capability(requirement: str, view: _ToolView) -> str | None:
        req_tokens = frozenset(_query_terms(requirement))
        for capability, cap_tokens in view.capability_tokens:
            if (
                capability == requirement
                or capability.startswith(requirement + ".")
                or capability.endswith("." + requirement)
            ):
                return capability
            if req_tokens and req_tokens.issubset(cap_tokens):
                return capability
        if req_tokens and req_tokens.issubset(view.name_tokens):
            return requirement
        return None

    @staticmethod
    def _score(
        view: _ToolView,
        *,
        query_text: str,
        terms: list[str],
        required_caps: tuple[str, ...],
        required_tags: tuple[str, ...],
        required_match_caps: list[str],
    ) -> tuple[float, list[str], list[str]]:
        score = 0.0
        matched_capabilities: list[str] = []
        matched_terms: list[str] = []
        for capability in required_match_caps:
            if capability not in matched_capabilities:
                matched_capabilities.append(capability)
            score += 6.0
        for tag in required_tags:
            score += 4.0
        term_set = set(terms)
        if terms:
            query_lower = query_text.lower()
            if query_lower and query_lower in view.tool.name.lower():
                score += 5.0
            name_overlap = term_set & view.name_tokens
            if name_overlap:
                score += 2.5 * len(name_overlap)
                for term in terms:
                    if term in name_overlap and term not in matched_terms:
                        matched_terms.append(term)
            for capability, cap_tokens in view.capability_tokens:
                overlap = term_set & cap_tokens
                if overlap:
                    score += 4.0 * len(overlap) / max(1, len(cap_tokens))
                    if capability not in matched_capabilities:
                        matched_capabilities.append(capability)
                    for term in terms:
                        if term in overlap and term not in matched_terms:
                            matched_terms.append(term)
            for tag, tag_tokens in view.tag_tokens:
                overlap = term_set & tag_tokens
                if overlap:
                    score += 1.5 * len(overlap)
                    for term in terms:
                        if term in overlap and term not in matched_terms:
                            matched_terms.append(term)
            description_overlap = term_set & view.description_tokens
            if description_overlap:
                score += 1.0 * min(len(description_overlap), 3)
                for term in terms:
                    if term in description_overlap and term not in matched_terms:
                        matched_terms.append(term)
            parameter_overlap = term_set & view.parameter_tokens
            if parameter_overlap:
                score += 0.5 * min(len(parameter_overlap), 3)
                for term in terms:
                    if term in parameter_overlap and term not in matched_terms:
                        matched_terms.append(term)
            for capability, _tokens in view.capability_tokens:
                if capability in query_lower and capability not in matched_capabilities:
                    matched_capabilities.append(capability)
                    score += 2.0
        return score, matched_capabilities, matched_terms
