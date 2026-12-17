#!/usr/bin/env python3
"""Sandbox test: os-mosdns block_https_rr switch (model 1.4.0).

Renders the config.yaml template with jinja2 in both states and
asserts the qtype 65 reject only appears when the switch is on,
at the head of main_sequence, and the rest of the sequence is
unchanged. Also checks model/form/migration wiring.

Needs jinja2 + pyyaml: PYTHONPATH=~/opt/pylibs python3 <this>
"""
import pathlib
import sys
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent
MODEL = ROOT / "src/opnsense/mvc/app/models/OPNsense/Mosdns/Mosdns.xml"
FORM = ROOT / "src/opnsense/mvc/app/controllers/OPNsense/Mosdns/forms/general.xml"
TEMPLATE = ROOT / "src/opnsense/service/templates/OPNsense/Mosdns/config.yaml"
MIGRATION = ROOT / "src/opnsense/mvc/app/models/OPNsense/Mosdns/Migrations/M1_4_0.php"

try:
    import jinja2
    import yaml
except ImportError:
    print("SKIP: jinja2/pyyaml missing (PYTHONPATH=~/opt/pylibs)")
    sys.exit(0)


class Helpers:
    @staticmethod
    def toList(_path):
        return []


def render(block_https_rr):
    general = {
        "enabled": "1",
        "listen_address": "0.0.0.0",
        "listen_port": "5353",
        "mode": "whitelist",
        "block_enabled": "1",
    }
    if block_https_rr is not None:
        general["block_https_rr"] = block_https_rr
    ctx = {
        "OPNsense": {
            "mosdns": {
                "general": general,
                "forward": {
                    "remote_upstreams": "tcp://1.1.1.1:53",
                    "local_upstreams": "223.5.5.5",
                    "remote_socks5": "",
                },
                "pfalias": {"enabled": "1"},
                "pfaliasd": {},
            }
        },
        "helpers": Helpers,
    }
    env = jinja2.Environment()
    text = env.from_string(TEMPLATE.read_text()).render(ctx)
    return text, yaml.safe_load(text)


def main_sequence(cfg):
    for plugin in cfg["plugins"]:
        if plugin.get("tag") == "main_sequence":
            return plugin["args"]
    raise AssertionError("main_sequence not found")


def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        sys.exit(1)


# 1. model: version 1.4.0, field default off
model = ET.parse(MODEL).getroot()
check("model version 1.4.0", model.findtext("version") == "1.4.0")
field = model.find("items/general/block_https_rr")
check("block_https_rr exists", field is not None)
check("block_https_rr BooleanField", field.get("type") == "BooleanField")
check("block_https_rr default 0", field.findtext("default") == "0")

# 2. form: field wired with label + help
form = ET.parse(FORM).getroot()
ids = [f.findtext("id") for f in form.findall("field")]
check("form has block_https_rr", "mosdns.general.block_https_rr" in ids)

# 3. migration present
mig = MIGRATION.read_text()
check("migration class", "class M1_4_0 extends BaseModelMigration" in mig)
check("migration namespace", "namespace OPNsense\\Mosdns\\Migrations;" in mig)

# 4. switch off / absent: no qtype rule, sequence unchanged
for value in ("0", None):
    text, cfg = render(value)
    seq = main_sequence(cfg)
    check(f"off({value}): no qtype 65 in render", "qtype 65" not in text)
    check(f"off({value}): head is custom block reject",
          seq[0]["exec"] == "reject 3")

# 5. switch on: reject 0 qtype 65 at head, then return, rest intact
text, cfg = render("1")
seq = main_sequence(cfg)
check("on: head reject 0", seq[0]["exec"] == "reject 0")
check("on: head matches qtype 65", seq[0]["matches"] == ["qtype 65"])
check("on: second return has_resp",
      seq[1]["exec"] == "return" and seq[1]["matches"] == ["has_resp"])
_, cfg_off = render("0")
check("on: remainder identical to off", seq[2:] == main_sequence(cfg_off))

print("ALL PASS")
