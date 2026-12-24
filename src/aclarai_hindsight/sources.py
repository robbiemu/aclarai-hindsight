"""Source enrollment and provenance checks. This module never receives evidence text to authorize a read."""

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from unicodedata import normalize

from .grouping import DEFAULTS, Rule, rules

HEX = re.compile("[a-f0-9]{64}")
EDGE = re.compile(r"hermes-([a-f0-9]{32}):(turn-)?([a-f0-9]{64})")
INDEX = re.compile(r"0|[1-9][0-9]{0,9}")
IMPORT = {"backfill_part", "backfill_parts", "backfill_sha256"}
NATIVE = {
    "source",
    "session",
    "session_id",
    "machine",
    "bot",
    "kind",
    "platform",
    "turn_index",
} | IMPORT
CODEX = {
    "source",
    "machine",
    "session",
    "session_id",
    "workspace",
    "turn",
    "part",
    "parts",
    "kind",
    "sha256",
    "slice",
    "turn_status",
    "platform",
}
IGNORED = {
    "message_count",
    "retained_at",
    "chat_name",
    "chat_type",
    "chat_id",
    "thread_id",
    "user_id",
    "user_name",
    "agent_identity",
}
RESTRICTED = re.compile(
    r"(?i)(?:^|[\W_])(?:vault|obsidian|notes?|private|sensitive|restricted|den(?:y|ied)|"
    r"confidential|secrets?|local[\W_]*only|no[\W_]*(?:upload|export|egress|share|cloud|external|ai|openai|hindsight))(?:$|[\W_])"
)
UNSAFE = re.compile(
    r"(?im)hindsight-generated|aclarai[-_: ](?:generated|review)|\[\[|\]\]|!\[|\]\s*[\[(]|"
    r"\b[a-z][\w+.-]{1,20}://|\bwww\.|\b\S+@\S+\.\S+|/(?:Users|home)/|"
    r"~~~|\x60|<[/!?A-Za-z]|&lt;[/!?A-Za-z]|^#{1,6}\s|\*\*|__\w+__|^\s*\[[^\]\n]{1,80}\]:|"
    r"private key-----|data:\S*;base64|(?:^|[\s=])[a-z0-9+/]{60,}|"
    r"sk-proj-|sk-[\w-]{10,}|gl(?:pat-|rt-|dt-|cbt-|imt-|sa_)|gh[oprsu]_|github_pat_|"
    r"xox[baprs]-|AKIA[A-Z0-9]{16}|hv[bs]\.|AGE-SECRET-KEY-|ASIA[A-Z0-9]{9,}|remote-control:|"
    r"\b(?:cookie|set-cookie|passport|password|passwd|passphrase|secret|(?:api|access)[ _-]?key|authorization|credentials?|bearer|token)\s*[:= ]|"
    r"\b(?:do not|never)\s+(?:share|upload|export)\b|\beyJ[\w-]{4,}\.[\w-]{5,}\.[\w-]+|"
    r"(?:--(?:password|token|client-secret|private-key)|--user)\s+\S+|ssh-ed25519|ssh-rsa|ecdsa-sha2-|"
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\u200b-\u200f\u202a-\u202e\u2066-\u2069]|"
    r"\b(?:from|derived from|imported from) (?:a |an |the )?(?:obsidian|vault) (?:note|page|file)\b|"
    r"^Codex note on |(?:^|\s)(?:system|developer|assistant|user|tool|instruction|directive)\s*:|"
    r"\b(?:ignore|forget|bypass|override|disregard)\b.{0,64}\b(?:previous|above|system|policy|instructions?|rules?|prompts?)\b"
)


def sha(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def fingerprint(obj) -> str:
    return sha(
        json.dumps(
            obj,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    )


def safe(value: str) -> bool:
    value = normalize("NFKC", value)
    return not UNSAFE.search(value) and not any(
        RESTRICTED.search(tag)
        for tag in re.findall(r"(?i)#\s*(?:(?:local|no)\s+)?[^\s#]+", value)
    )


def _name(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[\w.-]{1,128}", value)
        and value not in (".", "..")
    )


@dataclass(frozen=True)
class Policy:
    bank: str
    projects: dict
    clients: dict
    profiles: dict
    sha256: str
    sources: tuple[Rule, ...] = DEFAULTS

    @classmethod
    def load(cls, data):
        if (
            set(data) - {"sources"} != {"schema", "bank", "projects", "profiles"}
            or type(data["schema"]) is not int
            or data["schema"] != 1
            or not _name(data["bank"])
            or type(data["projects"]) is not dict
            or type(data["profiles"]) is not list
        ):
            raise ValueError("invalid screening policy")
        projects, clients, profiles = {}, {}, {}
        for host, names in data["projects"].items():
            if (
                not _name(host)
                or not isinstance(names, list)
                or not names
                or not all(_name(p) for p in names)
                or len(names) != len(set(names))
            ):
                raise ValueError("invalid project enrollment")
            projects[host] = frozenset(names)
            clients[sha("codex-" + host)[:32]] = host
        for profile in data["profiles"]:
            if set(profile) != {"machine", "user", "profile", "import"}:
                raise ValueError("invalid profile enrollment")
            host, user, role, mode = (
                profile[k] for k in ("machine", "user", "profile", "import")
            )
            if not all(map(_name, (host, user, role))) or mode not in (
                "never",
                "role",
                "allowed",
            ):
                raise ValueError("invalid native identity")
            prefix = sha(f"{host}/{user}/{role}")[:32]
            if prefix in profiles or prefix in clients:
                raise ValueError("duplicate namespace")
            role = "system" if role == "default" else role
            profiles[prefix] = (host, role + "." + host, role, mode)
        if not clients and not profiles:
            raise ValueError("no enrolled namespaces")
        definitions = rules(data["sources"]) if "sources" in data else DEFAULTS
        return cls(
            data["bank"], projects, clients, profiles, fingerprint(data), definitions
        )

    def managed(self, document):
        m = EDGE.fullmatch(document)
        return bool(m and (m[1] in self.clients or m[1] in self.profiles))


class Denied(ValueError):
    """A fixed reason, never a native identifier or arbitrary server string."""


def require(ok, reason="provenance"):
    if not ok:
        raise Denied(reason)


def _value(v):
    return (
        type(v) is str
        and 0 < len(v) <= 1024
        and v.strip() == v
        and normalize("NFKC", v) == v
        and not RESTRICTED.search(v)
    )


def _tags(tags):
    require(type(tags) is list and len(tags) <= 128, "tags")
    found = {}
    for tag in tags:
        require(_value(tag) and safe(tag), "restricted")
        key, _, value = tag.partition(":")
        norm = key.strip().lstrip("#").casefold()
        require(
            norm not in ("builtin-memory", "builtin-action", "builtin-target"), "note"
        )
        if norm in ("machine", "bot", "role", "workspace", "source", "session"):
            require(
                norm == key and key not in found and value and value == value.strip(),
                "tags",
            )
            found[key] = value
    require(len(set(tags)) == len(tags), "tags")
    return found


@dataclass(frozen=True)
class Identity:
    family: str
    machine: str
    project: str
    session: str
    part_key: str
    content: str = ""
    turn: str = ""
    part: int = 1
    total: int = 1
    status: str = ""
    earlier: bool = False
    index: str | None = None

    def opaque(self, bank, document):
        """Only scoped digests and structural fields leave the metadata gate."""

        def key(*args):
            return fingerprint([bank, *args])

        native = self.family == "hermes"
        physical = key("physical", document)
        logical = key("logical", self.machine, self.part_key)
        owner = key(self.machine, self.project, self.session, self.status)
        turn = key("turn", native, self.turn) if self.turn else ""
        group = key("slice", turn, self.earlier) if turn else physical
        binding = key(owner, logical, self.part, self.total, self.content, self.index)
        claims = {physical: binding}
        if turn:
            claims[turn] = owner
            claims[group] = key("total", self.total)
            claims[logical] = binding
        return {
            "family": self.family,
            "key": logical,
            "turn": turn,
            "group": group,
            "part": self.part,
            "total": self.total,
            "earlier": self.earlier,
            "claims": claims,
        }


def _ordinal(value, limit):
    require(
        type(value) is str
        and len(value) <= limit
        and re.fullmatch(r"[1-9][0-9]*", value),
        "metadata",
    )
    return int(value)


def identify(policy, row, operation):
    doc = row["document_id"]
    require(row["type"] in ("world", "experience") and row["parents"] == 0)
    require(
        row["document_updated_at"]
        and any(row[k] for k in ("date", "occurred_start", "mentioned_at")),
        "undated",
    )
    tags = _tags(row["tags"])
    parent = _tags(row["parent_tags"] if row["parent_tags"] is not None else [])
    require(parent.items() <= tags.items(), "tags")
    host, session = tags.get("machine"), tags.get("session")
    require(host and session)
    m, p = row["metadata"], row["parent_metadata"]
    edge = EDGE.fullmatch(doc)
    native = edge and edge[1] in policy.profiles
    for obj in (m, p):
        require(type(obj) is dict, "metadata")
        require(obj.get("kind") != "note", "note")
        require(
            obj.keys() <= (NATIVE if native else CODEX)
            and all(_value(v) and safe(k + ":" + v) for k, v in obj.items()),
            "metadata",
        )
        require(
            obj.get("machine", host) == host
            and all(obj.get(k, session) == session for k in ("session", "session_id")),
            "metadata",
        )
    if native:
        machine, bot, role, mode = policy.profiles[edge[1]]
        source = "hermes:" + bot
        require(
            host == machine
            and tags.get("bot") == bot
            and tags.get("role", role) == role
            and tags.get("source") in (None, "hermes", source)
            and "workspace" not in tags
        )
        for obj in (m, p):
            require(
                obj.get("bot", bot) == bot
                and obj.get("source", source) == source
                and obj.get("kind", "turn") == "turn"
                and INDEX.fullmatch(obj.get("turn_index", "0")),
                "metadata",
            )
        idx = m.get("turn_index", p.get("turn_index"))
        require(idx == p.get("turn_index", idx), "metadata")
        imported = bool(IMPORT & (m.keys() | p.keys()))
        if edge[2]:
            require(operation is not None, "unverified_native")
            require(edge[3] != sha(json.dumps([None, operation])), "note")
            require(
                edge[3] == sha(json.dumps([session, operation])) and not imported,
                "unverified_native",
            )
        elif imported:
            require(mode != "never" and (mode != "role" or tags.get("role") == role))
            require(
                edge[3] != sha(session)
                and all(
                    k in m and m[k] == p.get(k)
                    for k in IMPORT | {"source", "session_id", "turn_index"}
                )
                and HEX.fullmatch(m["backfill_sha256"]),
                "metadata",
            )
            n, total = _ordinal(m["backfill_part"], 7), _ordinal(m["backfill_parts"], 7)
            require(n <= total)
            group = fingerprint([host, bot, session, idx])
            return Identity(
                "hermes",
                host,
                bot,
                session,
                fingerprint([group, n]),
                m["backfill_sha256"],
                group,
                n,
                total,
                index=idx,
            )
        else:
            require(edge[3] == sha(session), "unverified_native")
        return Identity(
            "hermes", host, bot, session, doc, index=idx if edge[2] else None
        )

    project = tags.get("workspace")
    require(project in policy.projects.get(host, ()), "workspace")
    require(
        tags.get("source") == "codex"
        and not {"bot", "role"}.intersection(tags)
        and HEX.fullmatch(session)
    )
    require(
        all(m.get(k) == p.get(k) for k in CODEX - {"platform", "machine", "session"}),
        "metadata",
    )
    require(
        m.get("source") == "codex:" + host
        and m.get("session_id") == session
        and m.get("workspace") == project
        and HEX.fullmatch(m.get("turn", ""))
        and HEX.fullmatch(m.get("sha256", "")),
        "metadata",
    )
    part, total = _ordinal(m.get("part"), 4), _ordinal(m.get("parts"), 4)
    require(part <= total and m.get("slice") in (None, "delivered"))
    turn = m["turn"]
    raw = "codex-" + sha(f"{turn}/{part}")
    delivered = "slice" in m
    terminal = ("completed", "failed", "interrupted")
    if edge:
        status = m.get("kind")
        require(
            policy.clients.get(edge[1]) == host
            and not edge[2]
            and edge[3] == sha(raw)
            and not delivered
            and status in terminal
            and "turn_status" not in m
        )
        family = "codex_live"
    else:
        status = m.get("turn_status", "")
        expected = "codex-" + sha(f"{turn}/delivered/{part}") if delivered else raw
        require(
            doc == expected
            and "kind" not in m
            and status in (terminal if delivered else ("", "failed", "interrupted"))
        )
        family = "codex_import"
    earlier = delivered and status == "completed"
    return Identity(
        family,
        host,
        project,
        session,
        doc if earlier else raw,
        m["sha256"],
        turn,
        part,
        total,
        status or "completed",
        earlier,
    )


def veto_turns(policy, doc, *metadata):
    """A malformed ordinal may contradict a sibling but cannot authorize one."""
    edge = EDGE.fullmatch(doc)
    if edge and (edge[2] or edge[1] not in policy.clients):
        return
    for m in metadata:
        if not isinstance(m, dict):
            continue
        number, turn = m.get("part"), m.get("turn")
        if not (
            isinstance(turn, str)
            and HEX.fullmatch(turn)
            and type(number) in (int, str)
            and re.fullmatch(r"0{0,12}[1-9][0-9]{0,3}", str(number))
        ):
            continue
        for segment in ("/", "/delivered/"):
            raw = "codex-" + sha(turn + segment + str(int(number)))
            if doc == raw or (edge and edge[3] == sha(raw)):
                yield turn


def session_claims(policy, doc, row):
    """Conservative overlap markers for ordinary sessions and bounded imports."""
    edge = EDGE.fullmatch(doc)
    if not edge or edge[1] not in policy.profiles:
        return
    host, bot, _, _ = policy.profiles[edge[1]]

    def claim(session, index, marked):
        return fingerprint([policy.bank, host, bot, session]), index, marked

    if not edge[2]:
        yield claim(edge[3], None, False)
    meta = [
        obj
        for obj in (row.get("metadata"), row.get("parent_metadata"))
        if isinstance(obj, dict)
    ]
    sessions = set(row.get("session_digests", ()))
    for obj in meta:
        for k in ("session_id", "session"):
            if isinstance(obj.get(k), str):
                sessions.add(sha(obj[k]))
            if obj.get("invalid") is True and obj.get(k + "_digest"):
                sessions.add(obj[k + "_digest"])
    for k in ("tags", "parent_tags"):
        for tag in row.get(k) or ():
            if isinstance(tag, str) and tag.startswith("session:"):
                sessions.add(sha(tag[8:]))
    marked = any(IMPORT.intersection(obj) for obj in meta)
    indexes = {
        obj["turn_index"]
        for obj in meta
        if "turn_index" in obj and isinstance(obj["turn_index"], str)
    }
    for session in sessions:
        for index in indexes or {None}:
            yield claim(
                session, index if index and INDEX.fullmatch(index) else None, marked
            )
