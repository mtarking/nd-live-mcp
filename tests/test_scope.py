"""Which ND policy/device templates NaC VXLAN covers (scripts/nac_vxlan_scope.py)."""

from __future__ import annotations

from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.catalog_excluded_templates import render_catalog
from scripts.gen_policy_json_params_html import render_excluded
from scripts.nac_vxlan_scope import checks, match, out_of_scope, sections

USER = [{"name": "SERIAL_NUMBER", "internal": True}, {"name": "VRF_NAME", "internal": False}]
INTERNAL = [{"name": "SERIAL_NUMBER", "internal": True}]


@pytest.mark.parametrize(
    ("name", "platforms", "tree", "rule"),
    [
        ("ios_xe_vrf_rt", ["ios-xe"], USER, 0),
        ("csr_bgp_neighbor", ["ios-xe"], USER, 0),
        ("ios_xr_RPL", ["ios-xr"], USER, 0),
        ("pnp-vlan", ["ios-xe", "ios-xr"], USER, 0),
        ("netflow_sampler", ["n7k"], USER, 1),
        ("bgp_max_paths", ["n9k", "n7k"], USER, 1),
        ("switch_default_config_n7k", ["n7k", "vdc"], USER, 1),
        ("ios_xe_telemetry_cli", ["n9k"], USER, 2),
        ("ios_xr_example", ["all"], USER, 2),
        ("ipfm_vrf", ["n9k"], USER, 2),
        ("nexus_cloud", ["n9k"], USER, 2),
        ("nfm_switch_user", ["n9k"], USER, 2),
        ("sonic_route_map", ["sonic"], USER, 2),
        ("temp_custom_tor_pairing_id", ["all"], USER, 2),
        ("vrf_jython_internal", ["all"], USER, 3),
        ("vrf_ipfm_pim_asm", ["n9k"], USER, 4),
        ("import_type", ["all"], USER, 5),
        ("interface_top", ["all"], USER, 5),
        ("base_evpn", ["n3k"], [], 6),
        ("hidden_params", ["others"], INTERNAL, 6),
        ("base_evpn", ["n9k"], [], None),
        ("hidden_params", ["all"], INTERNAL, None),
        ("mark_switch", ["ios-xe", "ios-xr", "all"], [], None),
        ("base_bgp_external", ["all", "ios-xe", "ios-xr"], USER, None),
        ("leaf_bgp_asn", ["sonic", "all"], USER, None),
        ("internal_vrf", ["n9k"], USER, None),
        ("import_type_extra", ["n9k"], USER, None),
        ("vrf_rt", ["all"], USER, None),
    ],
)
def test_match(name: str, platforms: list[str], tree: list[dict[str, Any]], rule: int | None) -> None:
    hit = match(name, platforms, tree)
    assert (hit[0] if hit else None) == rule
    assert (out_of_scope(name, platforms, tree) is None) is (rule is None)


@pytest.mark.parametrize(
    ("name", "platforms", "tree", "rules"),
    [
        ("ios_xe_vrf_rt", ["ios-xe"], [], [0, 2, 6]),
        ("feature_mpls_ldp", ["n9k", "n7k", "n3k"], [], [1]),
        ("switch_default_config_n7k", ["n7k", "vdc"], [], [1, 6]),
        ("nexus_cloud_internal", ["n9k"], USER, [2, 3]),
        ("ios_xe_telemetry_cli", ["n9k"], USER, [2]),
        ("vrf_rt", ["all"], USER, []),
    ],
)
def test_checks_reports_every_rule(name: str, platforms: list[str], tree: list[dict[str, Any]],
                                   rules: list[int]) -> None:
    assert [index for index, _ in checks(name, platforms, tree)] == rules


def test_every_reason_has_a_catalog_section() -> None:
    reasons = {reason for _, reason, _, _ in sections()}
    found = checks("nexus_cloud_ipfm_internal", ["ios-xe"], []) + checks("import_type", ["n7k"], [])
    assert {reason for _, reason in found} <= reasons


@pytest.fixture
def catalog_snapshot():
    return SimpleNamespace(
        source={"nd_version": "4.3.1.175", "host": "https://nd.example", "captured": "2026-11-24"},
        details={
            "nfm_example_internal": {"supportedPlatforms": ["all"], "description": "Config <script> & notes",
                                     "parameters": [{"parameterType": "structureArray"}]},
            "ios_xe_example": {"supportedPlatforms": ["ios-xe"], "description": "IOS example", "parameters": []},
            "kept_example": {"supportedPlatforms": ["n9k"], "description": "Kept", "parameters": []},
        },
        tree=lambda _name: USER,
    )


class CatalogPage(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.templates = Counter()
        self.ids = set()
        self.links = []

    def handle_starttag(self, tag, attrs) -> None:
        attrs = dict(attrs)
        if "data-template" in attrs:
            self.templates[attrs["data-template"]] += 1
        if "id" in attrs:
            assert attrs["id"] not in self.ids
            self.ids.add(attrs["id"])
        for attribute in ("href", "src"):
            if attribute in attrs:
                self.links.append(attrs[attribute])


def test_html_catalog_preserves_rule_overlaps_and_unique_excluded_total(catalog_snapshot):
    shell = (Path(__file__).resolve().parents[1] / "scripts/policy_json_params_docs/page.html").read_text()
    output = render_excluded(shell, catalog_snapshot)
    parsed = CatalogPage()
    parsed.feed(output)
    assert parsed.templates == {"nfm_example_internal": 2, "ios_xe_example": 2}
    assert "2 of 3 captured policy/device templates are excluded" in output
    assert "Only this rule" in output and "Also excluded by" in output
    assert "no</td><td>no</td>" in output
    _, excluded = render_catalog(catalog_snapshot)
    assert excluded == len(parsed.templates)


def test_html_catalog_escapes_nd_text_and_embeds_all_dependencies(catalog_snapshot):
    shell = (Path(__file__).resolve().parents[1] / "scripts/policy_json_params_docs/page.html").read_text()
    output = render_excluded(shell, catalog_snapshot)
    assert "Config &lt;script&gt; &amp; notes" in output
    assert "Config <script>" not in output
    assert "<style>" in output and "<script>" in output
    assert "@@" not in output
    parsed = CatalogPage()
    parsed.feed(output)
    assert all(link.startswith("#") and link[1:] in parsed.ids for link in parsed.links)
    assert 'aria-label="Filter rules"' in output
