"""Which ND policy/device templates NaC VXLAN covers.

A template is out of scope when its supported platforms are only `ios-xe`
and/or `ios-xr`, when it lists `n7k` or `vdc` among its platforms, when its
name matches one of the name rules below, or when it has no user-settable
parameter and lists neither `all` nor `n9k`. Such templates are left out of
`resources/policy_json_params.yml`, the generated reference pages and the
registry candidates of the drift report; `catalog_excluded_templates.py` lists
them rule by rule.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any

ONLY_PLATFORMS = frozenset({"ios-xe", "ios-xr"})
ANY_PLATFORMS = frozenset({"n7k", "vdc"})
NAME_PREFIXES = ("ios_xe", "ios_xr_", "ipfm_", "nexus_cloud", "nfm_", "sonic_", "temp_")
NAME_SUFFIXES = ("_internal",)
NAME_PARTS = ("_ipfm_",)
NAMES = ("import_type", "interface_top")
# A template without user-settable parameters is still covered when it lists one of these.
PARAMLESS_KEPT_PLATFORMS = frozenset({"all", "n9k"})

_ONLY_REASON = f"{'/'.join(sorted(ONLY_PLATFORMS))} only"
_ANY_REASON = f"{'/'.join(sorted(ANY_PLATFORMS))} platform"
_NO_PARAMS_REASON = "no user-settable parameters"


def _prefix(p: str) -> str:
    return f"{p}* template"


def _suffix(s: str) -> str:
    return f"*{s} template"


def _part(s: str) -> str:
    return f"*{s}* template"


def _named(n: str) -> str:
    return f"{n} template"


def checks(name: str, platforms: Iterable[str] | None, tree: list[dict[str, Any]]) -> list[tuple[int, str]]:
    """Return every rule a template matches, in rule order, as (index into `rules()`, reason).

    Each individual rule (every name pattern separately) has one fixed reason,
    listed by `sections()`. An empty list means NaC VXLAN covers the template.
    `tree` is the template's top-level parameters from `template_meta.template_tree`.
    """
    listed = {str(p).lower() for p in platforms or ()}
    lowered = name.lower()
    found: list[tuple[int, str]] = []
    if listed and listed <= ONLY_PLATFORMS:
        found.append((0, _ONLY_REASON))
    if listed & ANY_PLATFORMS:
        found.append((1, _ANY_REASON))
    found += [(2, _prefix(p)) for p in NAME_PREFIXES if lowered.startswith(p)]
    found += [(3, _suffix(s)) for s in NAME_SUFFIXES if lowered.endswith(s)]
    found += [(4, _part(s)) for s in NAME_PARTS if s in lowered]
    found += [(5, _named(n)) for n in NAMES if lowered == n]
    if all(node["internal"] for node in tree) and not listed & PARAMLESS_KEPT_PLATFORMS:
        found.append((6, _NO_PARAMS_REASON))
    return found


def match(name: str, platforms: Iterable[str] | None, tree: list[dict[str, Any]]) -> tuple[int, str] | None:
    """Return (index into `rules()`, reason) for the first rule a template matches, or None."""
    found = checks(name, platforms, tree)
    return found[0] if found else None


def out_of_scope(name: str, platforms: Iterable[str] | None, tree: list[dict[str, Any]]) -> str | None:
    """Return why NaC VXLAN does not cover a template, or None when it does."""
    hit = match(name, platforms, tree)
    return hit[1] if hit else None


def rules(code: Callable[[str], str] = str) -> list[str]:
    """One phrase per rule kind, in `checks` index order, each completing "templates ..."."""
    return [
        f"whose supported platforms are only {_either(sorted(ONLY_PLATFORMS), code, 'and/or')}",
        f"that list {_either(sorted(ANY_PLATFORMS), code)} among their platforms",
        f"whose name starts with {_either(NAME_PREFIXES, code)}",
        f"whose name ends with {_either(NAME_SUFFIXES, code)}",
        f"whose name contains {_either(NAME_PARTS, code)}",
        f"named {_either(NAMES, code)}",
        f"that have no user-settable parameters unless they list {_either(sorted(PARAMLESS_KEPT_PLATFORMS), code)}",
    ]


def sections(code: Callable[[str], str] = str) -> list[tuple[int, str, str, str]]:
    """Every individual rule, in order: (index into `rules()`, reason from `checks`, phrase, label).

    `phrase` completes "templates ..."; `label` is a short form ("starts with `nfm_`").
    """
    phrases = rules(code)
    return [
        (0, _ONLY_REASON, phrases[0], f"only {_either(sorted(ONLY_PLATFORMS), code, 'and/or')}"),
        (1, _ANY_REASON, phrases[1], f"lists {_either(sorted(ANY_PLATFORMS), code)}"),
        *[(2, _prefix(p), f"whose name starts with {code(p)}", f"starts with {code(p)}") for p in NAME_PREFIXES],
        *[(3, _suffix(s), f"whose name ends with {code(s)}", f"ends with {code(s)}") for s in NAME_SUFFIXES],
        *[(4, _part(s), f"whose name contains {code(s)}", f"contains {code(s)}") for s in NAME_PARTS],
        *[(5, _named(n), f"named {code(n)}", f"named {code(n)}") for n in NAMES],
        (6, _NO_PARAMS_REASON, phrases[6], _NO_PARAMS_REASON),
    ]


def describe_scope(code: Callable[[str], str] = str) -> str:
    """All rules as one phrase completing "templates ..."; `code` formats each literal."""
    phrases = rules(code)
    return f"{', '.join(phrases[:-1])}, or {phrases[-1]}"


def _either(items: Sequence[str], code: Callable[[str], str], last: str = "or") -> str:
    shown = [code(i) for i in items]
    return shown[0] if len(shown) == 1 else f"{', '.join(shown[:-1])} {last} {shown[-1]}"
