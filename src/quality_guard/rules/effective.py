"""The rules that hold for one kind of code in its languages."""

from __future__ import annotations

from typing import Any

from quality_guard.rules.guard import check_overridden
from quality_guard.rules.house import ConfigError, HouseRules
from quality_guard.rules.merge import RuleError, apply_override, merge
from quality_guard.rules.repofile import REPO_FILE, RepoFile


def effective_rules(
    house: HouseRules, repo: RepoFile | None, kind: str, *languages: str
) -> dict[str, Any]:
    """Merge house, kind, language and the repository's overrides, in that order.

    An override of a section these layers do not have belongs to another kind or
    language and is left out here.
    """
    rules = merge(house.house, house.kinds.get(kind, {}))
    for language in languages:
        rules = merge(rules, house.languages.get(language, {}))
    without_overrides = rules
    for index, entry in enumerate(repo.override if repo else []):
        if entry.path.split(".")[0] not in rules:
            continue
        try:
            rules = apply_override(rules, entry.to_override())
        except RuleError as error:
            raise ConfigError(f"{REPO_FILE}: override[{index}]: {error}") from error
    if repo and repo.override:
        check_overridden(without_overrides, rules, REPO_FILE)
    return rules
