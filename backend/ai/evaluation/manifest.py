"""Versioned experiment manifests. One manifest holds one split, never both."""

import hashlib
import json
from collections.abc import Iterable
from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from backend.ai.contracts import CommitSha, Contract, RepoPath, Text


class Split(StrEnum):
    DEVELOPMENT = "development"  # may be used to tune prompts and rules
    HELD_OUT = "held_out"  # untouched until settings are frozen


class Scenario(Contract):
    """Components are repository-relative file paths.

    ``impacted_components`` lists what is affected *besides* the changed files.
    ``None`` means no ground truth; ``()`` means nothing else is affected.
    """

    scenario_id: Text
    split: Split
    repository_id: Text
    base_commit: CommitSha
    target_commit: CommitSha
    category: Text
    changed_components: tuple[RepoPath, ...] = Field(min_length=1)
    impacted_components: tuple[RepoPath, ...] | None
    ground_truth_source: Text | None = None  # how it was observed

    @model_validator(mode="after")
    def consistent(self):
        truth = self.impacted_components
        if truth is not None:
            if set(truth) & set(self.changed_components):
                raise ValueError("Ground truth must not repeat a changed component")
            if self.ground_truth_source is None:
                raise ValueError("Ground truth needs a stated source")
        return self


class Manifest(Contract):
    schema_version: Literal["1"] = "1"
    manifest_id: Text
    version: Text
    split: Split
    synthetic: bool  # invented data: never reportable as a research result
    scenarios: tuple[Scenario, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def one_split_and_unique(self):
        if any(s.split != self.split for s in self.scenarios):
            raise ValueError("Every scenario must belong to the manifest's split")
        for label, keys in (
            ("scenario IDs", [s.scenario_id for s in self.scenarios]),
            ("commit pairs", [_commits(s) for s in self.scenarios]),
        ):
            if len(keys) != len(set(keys)):
                raise ValueError(f"Duplicate {label}")
        return self

    def fingerprint(self) -> str:
        data = json.dumps(self.model_dump(mode="json"), sort_keys=True)
        return hashlib.sha256(data.encode()).hexdigest()


def _commits(scenario: Scenario) -> tuple[str, str, str]:
    return scenario.repository_id, scenario.base_commit, scenario.target_commit


def check_separation(manifests: Iterable[Manifest]) -> None:
    """Refuse any scenario ID or commit pair that appears in both splits."""
    seen: dict[object, Split] = {}
    for manifest in manifests:
        for scenario in manifest.scenarios:
            for key in (scenario.scenario_id, _commits(scenario)):
                if seen.setdefault(key, manifest.split) != manifest.split:
                    raise ValueError(
                        f"{scenario.scenario_id} appears in both development and "
                        "held-out data"
                    )


def load_manifest(path, split: Split) -> Manifest:
    """The caller names the split it expects, so the wrong file cannot slip in."""
    with open(path, encoding="utf-8") as handle:
        manifest = Manifest.model_validate_json(handle.read())
    if manifest.split != split:
        raise ValueError(f"Expected {split.value} data, got {manifest.split.value}")
    return manifest
