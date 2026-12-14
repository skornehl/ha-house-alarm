"""quality_scale.yaml lists every rule (hassfest does not check custom integrations).

And what the rules ask for that nothing else checks: a description for every
field of the forms.
"""

from __future__ import annotations

from collections.abc import Iterator
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

FILE = Path(__file__).parent.parent / "custom_components" / "house_alarm" / "quality_scale.yaml"
TEXTS = [FILE.with_name("strings.json"), *sorted(FILE.with_name("translations").glob("*.json"))]

# The description of the step covers them: the same placeholders, and an empty
# field means the same for all.
DESCRIBED_BY_THEIR_STEP = {
    ("options", "texts", field)
    for field in (
        "intrusion_home_title", "intrusion_home_message",
        "intrusion_away_title", "intrusion_away_message",
        "water_title", "water_message",
        "smoke_title", "smoke_message",
        "carbon_monoxide_title", "carbon_monoxide_message",
        "gas_title", "gas_message",
        "heat_title", "heat_message",
    )
}

RULES = {
    "bronze": [
        "action-setup", "appropriate-polling", "brands", "common-modules", "config-flow",
        "config-flow-test-coverage", "dependency-transparency", "docs-actions", "docs-conditions",
        "docs-high-level-description", "docs-installation-instructions", "docs-removal-instructions",
        "docs-triggers", "entity-event-setup", "entity-unique-id", "has-entity-name", "runtime-data",
        "test-before-configure", "test-before-setup", "unique-config-entry",
    ],
    "silver": [
        "action-exceptions", "config-entry-unloading", "docs-configuration-parameters",
        "docs-installation-parameters", "entity-unavailable", "integration-owner",
        "log-when-unavailable", "parallel-updates", "reauthentication-flow", "test-coverage",
    ],
    "gold": [
        "devices", "diagnostics", "discovery", "discovery-update-info", "docs-data-update",
        "docs-examples", "docs-known-limitations", "docs-supported-devices", "docs-supported-functions",
        "docs-troubleshooting", "docs-use-cases", "dynamic-devices", "entity-category",
        "entity-device-class", "entity-disabled-by-default", "entity-translations",
        "exception-translations", "icon-translations", "reconfiguration-flow", "repair-issues",
        "stale-devices",
    ],
    "platinum": ["async-dependency", "inject-websession", "strict-typing"],
}

# hassfest: a comment must say what is missing, not point to a pull request.
PULL_REQUEST = re.compile(
    r"github\.com/[\w.-]+/[\w.-]+/pull/\d+|[\w.-]+/[\w.-]+#\d+|\bPR\s*#?\d+|(?<![\w&/])#\d{3,}\b",
    re.IGNORECASE,
)


class _UniqueKeyLoader(yaml.SafeLoader):
    """safe_load keeps the last of two equal keys; refuse them instead."""

    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(key, deep=deep) for key, _ in node.value]
        if duplicates := sorted({key for key in keys if keys.count(key) > 1}):
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate keys {duplicates}", node.start_mark
            )
        return super().construct_mapping(node, deep)


def _rules() -> dict[str, str | dict[str, str]]:
    return yaml.load(FILE.read_text(), Loader=_UniqueKeyLoader)["rules"]


async def test_duplicate_rules_are_refused() -> None:
    with pytest.raises(yaml.constructor.ConstructorError):
        yaml.load("rules:\n  strict-typing: done\n  strict-typing: todo\n", Loader=_UniqueKeyLoader)


async def test_every_rule_is_listed_once() -> None:
    expected = [rule for tier in RULES.values() for rule in tier]
    assert len(expected) == 54
    assert sorted(_rules()) == sorted(expected)


async def test_statuses_and_comments() -> None:
    """Platinum: every rule is done, or exempt with a reason."""
    for name, value in _rules().items():
        if isinstance(value, str):
            assert value == "done", name
            continue
        assert set(value) == {"status", "comment"}, name
        assert value["status"] in ("done", "exempt"), name
        assert value["comment"].strip(), name
        assert not PULL_REQUEST.search(value["comment"]), name


def _forms(texts: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """Yield flow, step and texts of every form; sections count as forms."""
    flows = {flow: texts[flow] for flow in ("config", "options")}
    flows |= {f"config_subentries.{key}": flow for key, flow in texts["config_subentries"].items()}
    for name, flow in flows.items():
        for step, form in flow["step"].items():
            yield name, step, form
            for key, section in form.get("sections", {}).items():
                yield name, f"{step}.{key}", section


@pytest.mark.parametrize("path", TEXTS, ids=lambda path: path.name)
async def test_every_field_has_a_description(path: Path) -> None:
    texts = json.loads(path.read_text())
    missing = {
        (flow, step, field)
        for flow, step, form in _forms(texts)
        for field, label in form.get("data", {}).items()
        # Repeating the label explains nothing.
        if form.get("data_description", {}).get(field, "").strip(" .") in ("", label)
    }
    assert missing == DESCRIBED_BY_THEIR_STEP
    for flow, step, _ in DESCRIBED_BY_THEIR_STEP:
        assert texts[flow]["step"][step]["description"]
