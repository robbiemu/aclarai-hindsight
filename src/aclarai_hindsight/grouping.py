"""Group only verified identities. No pattern in a policy grants reader access."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    name: str
    source: str
    delivery: str
    completeness: str
    synthesis: str
    workspace: str | None = None

    def matches(self, identity, delivery):
        if self.delivery != delivery:
            return False
        if self.workspace and self.workspace != identity.project:
            return False
        origin = (
            "hermes:" + identity.project
            if identity.family == "hermes"
            else "codex:" + identity.machine
        )
        return self.source in (origin, origin.partition(":")[0] + ":*")


DEFAULTS = (
    Rule("codex-live", "codex:*", "live", "turn", "document"),
    Rule("codex-import", "codex:*", "import", "turn", "document"),
    Rule("hermes-live", "hermes:*", "live", "document", "document"),
    Rule("hermes-backfill", "hermes:*", "backfill", "session", "document"),
)

_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}")


def rules(entries):
    """Compile a bounded, closed set. A custom list replaces the defaults."""
    if type(entries) is not list or not 1 <= len(entries) <= 128:
        raise ValueError("expected a nonempty source list")
    result = []
    for entry in entries:
        if type(entry) is not dict or set(entry) != {
            "name",
            "match",
            "completeness",
            "synthesis",
        }:
            raise ValueError("invalid source definition")
        match = entry["match"]
        name = entry["name"]
        if (
            type(name) is not str
            or not _NAME.fullmatch(name)
            or any(r.name == name for r in result)
            or type(match) is not dict
            or not {"source", "delivery"}
            <= match.keys()
            <= {"source", "delivery", "workspace"}
            or not all(type(v) is str for v in match.values())
        ):
            raise ValueError("invalid source name or match")
        source, delivery = match["source"], match["delivery"]
        family, _, producer = source.partition(":")
        workspace = match.get("workspace")
        if (
            producer != "*"
            and not _NAME.fullmatch(producer)
            or workspace is not None
            and (family != "codex" or not _NAME.fullmatch(workspace))
        ):
            raise ValueError("invalid source selector")
        options = {
            ("codex", "live"): ("turn",),
            ("codex", "import"): ("turn",),
            ("hermes", "backfill"): ("turn", "session"),
            ("hermes", "live"): ("document",),
        }
        scope, synthesis = entry["completeness"], entry["synthesis"]
        if (
            scope not in options.get((family, delivery), ())
            or synthesis not in ("document", "turn")
            or scope == "document"
            and synthesis != "document"
        ):
            raise ValueError("unsupported grouping strategy")
        result.append(Rule(name, source, delivery, scope, synthesis, workspace))
    return tuple(result)


def select(definitions, identity):
    if identity.family == "hermes":
        delivery = "backfill" if identity.turn else "live"
    else:
        delivery = "import" if identity.family == "codex_import" else "live"
    matches = [r for r in definitions if r.matches(identity, delivery)]
    return matches[0] if len(matches) == 1 else None
