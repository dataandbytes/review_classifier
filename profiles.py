"""Load product profiles: the issue types, components and rules for one product."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from config import NO_ISSUE, PRIMARY_CATEGORIES, WHOLE_UNIT

PROFILE_DIR = Path(__file__).parent / "profiles"


@dataclass(frozen=True)
class Profile:
    name: str
    company: str
    product: str
    issues: dict      # issue type -> {category, keywords, patterns}
    parts: dict       # component -> {keywords, patterns}

    @property
    def issue_types(self) -> list[str]:
        return [*self.issues, NO_ISSUE]

    @property
    def components(self) -> list[str]:
        return [*self.parts, WHOLE_UNIT]


def available_profiles() -> list[str]:
    return sorted(p.stem for p in PROFILE_DIR.glob("*.toml"))


def load_profile(name: str) -> Profile:
    """Load a bundled profile by name, or any profile by path to a .toml file."""
    path = Path(name) if name.endswith(".toml") else PROFILE_DIR / f"{name}.toml"
    if not path.is_file():
        raise ValueError(f"Unknown profile '{name}'. Available: {', '.join(available_profiles())}")
    with open(path, "rb") as f:
        data = tomllib.load(f)

    issues, parts = data.get("issue_types", {}), data.get("components", {})
    if not data.get("product") or not issues or not parts:
        raise ValueError(f"{path.name}: product, issue_types and components are required")
    for issue, rule in issues.items():
        if rule.get("category") not in PRIMARY_CATEGORIES:
            raise ValueError(f"{path.name}: '{issue}' has an unknown category")
    for label, rule in [*issues.items(), *parts.items()]:
        for pattern in rule.get("patterns", []):
            try:
                re.compile(pattern)
            except re.error as e:
                raise ValueError(f"{path.name}: bad pattern for '{label}': {e}") from e

    return Profile(path.stem, data.get("company", ""), data["product"], issues, parts)
