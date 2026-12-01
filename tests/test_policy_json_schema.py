"""Offline regressions for snapshot-generated Yamale policy validation."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest
import yaml
import yamale

from scripts.gen_policy_json_params_registry import Builder, build_schema
from scripts.compare_policy_json_params import compare_schema
from scripts.nac_vxlan_scope import out_of_scope
from scripts.template_meta import Snapshot


WORKSPACE = Path(__file__).resolve().parents[2]
COLLECTION = WORKSPACE / "ansible-dc-vxlan"
SNAPSHOT = WORKSPACE / "nd-native-templates-to-nac/4.3.1"


@pytest.fixture(scope="module")
def generated():
    snap = Snapshot(SNAPSHOT)
    old = yaml.safe_load((COLLECTION / "resources/policy_json_params.yml").read_text())
    registry = {}
    builder = Builder()
    for name, detail in snap.details.items():
        if not out_of_scope(name, detail.get("supportedPlatforms"), snap.tree(name)):
            entry = builder.template(detail, snap.content(name), old.get(name))
            if entry:
                registry[name] = entry
    schema = yamale.make_schema(content=yaml.safe_dump_all(build_schema(registry, snap), sort_keys=False))
    return registry, schema


@pytest.fixture
def rule():
    spec = importlib.util.spec_from_file_location(
        "policy_rule_550", COLLECTION / "roles/validate/files/rules/common/550_policy_json_params.py"
    )
    module = importlib.util.module_from_spec(spec)
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    module._load_registry()
    module._load_schema()
    return module


def model(template, variables, **extra):
    return {"vxlan": {"policy": {"policies": [
        {"name": "TEST-POLICY", "template_name": template, "template_vars": variables, **extra}
    ]}}}


def ace(**changes):
    return {"action": "permit", "sequence_number": 10, "protocol": "tcp", **changes}


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"sequence_number": 0}, "less than 1"),
        ({"sequence_number": 4294967296}, "greater than 4294967295"),
        ({"sequence_number": "10"}, "is not a int"),
        ({"sequence_number": True}, "is not a int"),
        ({"custom_protocol": 256}, "greater than 255"),
        ({"log": "true"}, "is not a bool"),
        ({"log": 1}, "is not a bool"),
        ({"dest_ip": "10.1.1.300/24"}, "is not a regex match"),
        ({"dest_port": "ssh port"}, "is not a regex match"),
        ({"remark_comment": "x" * 100}, "greater than 99"),
        ({"remark_comment": 'has "quotes"'}, "is not a regex match"),
        ({"action": "allow"}, "not in"),
        ({"colour": None}, "Unexpected element"),
        ({"dest_port": {"number": 22}}, "is not a str"),
    ],
)
def test_acl_rejects_invalid_values(rule, changes, message):
    errors = rule.Rule.match(model("ip_acl", {"ACES": [ace(**changes)]}))
    assert any(message in error for error in errors), errors
    assert all("Policy 'TEST-POLICY'" in error and "ACES[0]" in error for error in errors)
    if "colour" not in changes:
        assert any("Expected:" in error for error in errors)


@pytest.mark.parametrize("empty", [None, "", "   ", []])
def test_mandatory_keys_and_fields_need_values(rule, empty):
    errors = rule.Rule.match(model("ip_acl", {"ACES": empty}))
    assert any("ACES: Required field missing" in error for error in errors), errors
    errors = rule.Rule.match(model("ip_acl", {"ACES": [ace(sequence_number=empty)]}))
    assert any("sequence_number: Required field missing" in error for error in errors), errors


def test_schema_directly_validates_ranges_and_nested_fields(generated):
    _, schema = generated
    with pytest.raises(yamale.YamaleError, match="less than 1"):
        yamale.validate(schema, [({"ip_acl": {"ACES": [ace(sequence_number=0)]}}, "direct")], strict=True)
    with pytest.raises(yamale.YamaleError, match="Unexpected element"):
        yamale.validate(schema, [({"route_map_enhanced": {
            "entries": [{"sequence_number": 10, "action": "permit", "rule_entries": [{"bogus": 1}]}]
        }}, "direct")], strict=True)


def test_native_scalar_errors_have_no_placeholder_alternative(generated):
    _, schema = generated
    with pytest.raises(yamale.YamaleError) as failure:
        yamale.validate(
            schema.includes["policy_ip_acl_ACES"],
            [(ace(sequence_number="ten"), "direct")],
            strict=True,
        )
    errors = [error for result in failure.value.results for error in result.errors]
    assert len(errors) == 1
    assert "sequence_number" in errors[0] and "is not a int" in errors[0]


def test_placeholder_exemption_preserves_presence_structure_and_secrets(rule, monkeypatch):
    def do_not_read_environment(*_args):
        raise AssertionError("Policy validation must not resolve environment values")

    monkeypatch.setattr(rule.os, "getenv", do_not_read_environment)
    valid = ace(sequence_number="env_var_SEQ", log="env_var_LOG")
    assert rule.Rule.match(model("ip_acl", {"ACES": [valid]})) == []
    missing = ace()
    missing.pop("sequence_number")
    errors = rule.Rule.match(model("ip_acl", {"ACES": [valid, missing]}))
    assert len(errors) == 1
    assert "ACES[1].sequence_number: Required field missing" in errors[0]
    errors = rule.Rule.match(model("ip_acl", {"ACES": [ace(colour="env_var_COLOR")]}))
    assert len(errors) == 1 and "colour: Unexpected element" in errors[0]
    errors = rule.Rule.match(model("ip_acl", {"ACES": [ace(sequence_number={"value": "env_var_SEQ"})]}))
    assert any("is not a int" in error for error in errors)


def test_numeric_text_enum_and_placeholder_copy_does_not_change_encoding_input(rule):
    data = model("ip_acl", {"ACL_NAME": "MGMT", "ACES": [ace(
        sequence_number=4294967295, dest_port=22, dscp=46, log=False,
        remark_comment="env_var_COMMENT", custom_protocol="env_var_PROTOCOL"
    )]})
    original = copy.deepcopy(data)
    assert rule.Rule.match(data) == []
    assert data == original
    for changes in ({"sequence_number": "env_var_SEQ"}, {"log": "env_var_LOG"},
                    {"dest_ip": "env_var_IP"}, {"action": "env_var_ACTION"}):
        assert rule.Rule.match(model("ip_acl", {"ACES": [ace(**changes)]})) == []


def test_optional_empty_fields_raw_strings_and_parameterless_policies(rule):
    assert rule.Rule.match(model("ip_acl", {"ACES": [ace(dest_port=None, log=[], remark_comment="")]})) == []
    assert rule.Rule.match(model("ip_acl", {"ACES": '{"raw":"passed through"}'})) == []
    assert rule.Rule.match(model("vrf_rt", {})) == []
    assert rule.Rule.match(model("switch_freeform", None)) == []


@pytest.mark.parametrize(
    ("template", "variables", "message"),
    [
        ("lan_ptp_telemetry", {"TELEM_RCVR_IP_LIST": ["10.1.1.300"]}, "is not a ip"),
        ("lan_ptp_telemetry", {"TELEM_RCVR_IP_LIST": ["10.1.1.1/24"]}, "without a prefix"),
        ("lan_ptp_telemetry", {"TELEM_RCVR_IP_LIST": [None]}, "is not a ip"),
        ("vrf_rt", {"RT_IMPORT": [{"target": "65001:1"}]}, "is not a str"),
    ],
)
def test_scalar_array_items_are_validated(rule, template, variables, message):
    errors = rule.Rule.match(model(template, variables))
    assert any(message in error for error in errors), errors


def test_yaml_filename_receives_same_validation_and_read_errors_are_explicit(rule, tmp_path):
    filename = tmp_path / "policy.yaml"
    filename.write_text(yaml.safe_dump({"ACES": [ace(sequence_number=0)]}))
    data = model("ip_acl", None, filename=str(filename))
    assert any("less than 1" in error for error in rule.Rule.match(data))
    assert data["vxlan"]["policy"]["policies"][0]["template_vars"] is None
    filename.write_text("ACES: [")
    assert any("could not read YAML filename" in error for error in rule.Rule.match(data))
    filename.unlink()
    assert any("could not read YAML filename" in error for error in rule.Rule.match(data))
    assert rule.Rule.match(model("ip_acl", None, filename="external.cfg")) == []


def test_missing_schema_fails_closed(rule, monkeypatch):
    monkeypatch.delitem(rule._SCHEMA_CACHE.dict, "ip_acl")
    assert "no Yamale schema" in rule.Rule.match(model("ip_acl", {"ACES": [ace()]}))[0]


def test_every_documented_policy_passes_generated_schema(rule):
    meta = yaml.safe_load((WORKSPACE / "nd-live-mcp/scripts/policy_json_params_docs/templates.yml").read_text())
    failures = {
        template: errors
        for template in rule._REGISTRY_CACHE
        if (errors := rule.Rule.match(yaml.safe_load(meta[template]["example"])))
    }
    assert not failures


@pytest.mark.parametrize(
    ("template", "key", "field", "valid", "invalid", "message"),
    [
        ("ngoam_enhanced", "NGOAM_PROFILE_FLOWS", "flow_mac_source",
         "0011.2233.4455", "zzzz.2233.4455", "is not a mac"),
        ("static_route_v4_v6", "staticRoutes", "ipv4_prefix",
         "10.1.1.0/24", "2001:db8::/64", "IP version"),
        ("static_route_v4_v6", "staticRoutes", "ipv6_prefix",
         "2001:db8::/64", "10.1.1.0/24", "IP version"),
        ("static_route_v4_v6", "staticRoutes", "ipv4_prefix",
         "10.1.1.0/24", "10.1.1.1", "with a prefix length"),
    ],
)
def test_native_address_formats_and_nd_prefix_shape(rule, template, key, field, valid, invalid, message):
    meta = yaml.safe_load((WORKSPACE / "nd-live-mcp/scripts/policy_json_params_docs/templates.yml").read_text())
    data = yaml.safe_load(meta[template]["example"])
    row = data["vxlan"]["policy"]["policies"][0]["template_vars"][key][0]
    row[field] = valid
    assert rule.Rule.match(data) == []
    row[field] = invalid
    assert any(message in error for error in rule.Rule.match(data))


def test_comma_separated_ip_collection_uses_yamale_per_address(rule):
    meta = yaml.safe_load((WORKSPACE / "nd-live-mcp/scripts/policy_json_params_docs/templates.yml").read_text())
    data = yaml.safe_load(meta["route_map_enhanced"]["example"])
    row = data["vxlan"]["policy"]["policies"][0]["template_vars"]["entries"][0]["rule_entries"][0]
    for value in ("10.1.1.1, 2001:db8::1", "env_var_NEXT_HOPS"):
        row["next_hop_ip_collection"] = value
        assert rule.Rule.match(data) == []
    row["next_hop_ip_collection"] = "10.1.1.1,10.1.1.300"
    errors = rule.Rule.match(data)
    assert any("next_hop_ip_collection[1]" in error and "is not a ip" in error for error in errors)


@pytest.mark.parametrize(
    ("field", "constraint", "changed"),
    [
        ("SEQUENCE_NUMBER", "min", "2"),
        ("SEQUENCE_NUMBER", "max", "100"),
        ("REMARK_COMMENT", "max_length", "10"),
        ("DEST_PORT", "regex", "^[0-9]+$"),
    ],
)
def test_drift_detects_changed_live_constraints(generated, field, constraint, changed):
    registry, _ = generated
    snap = Snapshot(SNAPSHOT)
    tree = copy.deepcopy(snap.tree("ip_acl"))
    fields = next(node["fields"] for node in tree if node["name"] == "ACES")
    next(node for node in fields if node["name"] == field)[constraint] = changed
    docs = list(build_schema(registry, snap))
    assert compare_schema("ip_acl", registry["ip_acl"], snap.tree("ip_acl"), docs) == []
    differences = compare_schema("ip_acl", registry["ip_acl"], tree, docs)
    assert len(differences) == 1
    assert differences[0]["schema"] != differences[0]["live"]


def test_known_empty_entry_fields_encode_identically_to_omitted_fields(rule, monkeypatch):
    name = "ansible_collections.cisco.nac_dc_vxlan.plugins.plugin_utils.registry_loader"
    parts = name.split(".")
    for index in range(1, len(parts) + 1):
        package = ".".join(parts[:index])
        monkeypatch.setitem(sys.modules, package, types.ModuleType(package))
    sys.modules[name].RegistryLoader = types.SimpleNamespace(
        get_collection_path=lambda: str(COLLECTION),
        load=lambda *_args: rule._REGISTRY_CACHE,
    )
    spec = importlib.util.spec_from_file_location(
        "policy_prep_006", COLLECTION / "plugins/action/common/prepare_plugins/prep_006_policy_json_params.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def encode(row):
        data = model("ip_acl", {"ACES": [row]})
        assert rule.Rule.match(data) == []
        output = module.PreparePlugin(results={"model_extended": data}).prepare()["model_extended"]
        return output["vxlan"]["policy"]["policies"][0]["template_vars"]["ACES"]

    assert encode(ace(dest_port=[], log="   ", remark_comment=None)) == encode(ace())
    row = json.loads(encode(ace(log=False, custom_protocol=0)))["ACES"][0]
    assert row["LOG"] == "false" and row["CUSTOM_PROTOCOL"] == "0"
