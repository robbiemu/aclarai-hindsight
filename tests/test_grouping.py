"""Source selection never weakens provenance or multipart denial checks."""

import json
from dataclasses import replace

import pytest
from aclarai_hindsight.coverage import admit
from aclarai_hindsight.native import Unverified
from aclarai_hindsight.screening import Policy, Snapshot
from test_screening import POLICY, Source, codex, native, pair, uid, units


def definition(**extra):
    return dict(
        {
            "name": "lab-importer",
            "match": {"source": "hermes:*", "delivery": "backfill"},
            "completeness": "session",
            "synthesis": "document",
        },
        **extra,
    )


def configured(*entries):
    return Policy.load(
        {
            "schema": 1,
            "bank": "sample",
            "projects": {"desk": ["research"]},
            "profiles": [
                dict(
                    machine="desk",
                    user="tester",
                    profile="default",
                    **{"import": "role"},
                )
            ],
            "sources": list(entries),
        }
    )


def parts(turns=(1, 1, 2, 3)):
    return [
        native(i, session="multi", ordinal=t, batch=(i, len(turns)))
        for i, t in enumerate(turns, 1)
    ]


def test_session_parts_preserve_individual_proofs_and_whole_requests():
    rows = parts()
    src = Source(*reversed(rows))
    shot = src.snapshot()
    meta = shot.meta["documents"]
    assert len({d["group"] for d in meta.values()}) == 1
    assert len({d["turn_group"] for d in meta.values()}) == 3
    assert len({d["key"] for d in meta.values()}) == 4
    with pytest.raises(Unverified):
        shot.requested(shot.token, list(meta)[:-1])
    assert units(src) == {uid(i) for i in range(1, 5)}
    src.texts[uid(4)] = ("The result is #private", None)
    assert not units(src)
    assert len(src.reads[-1]) == 4


@pytest.mark.parametrize(
    "case",
    [
        "absent",
        "empty",
        "excluded",
        "pending",
        "total",
        "reversed",
        "skipped",
        "overlap",
        "duplicate",
        "restricted_duplicate",
        "empty_duplicate",
    ],
)
def test_denied_sibling_anywhere_keeps_all_backfill_text_private(case):
    rows = parts()
    src = Source(*rows)
    last = rows[-1]
    if case == "absent":
        src.rows.pop()
    if case == "empty":
        src.empty = [src.rows.pop()]
    if case == "excluded":
        last["tags"].append("#private")
    if case == "pending":
        src.attempts = pair(last, 4, state="pending")
    if case in ("total", "reversed", "skipped"):
        k, v = {
            "total": ("backfill_parts", "5"),
            "reversed": ("turn_index", "1"),
            "skipped": ("turn_index", "4"),
        }[case]
        last["metadata"][k] = last["parent_metadata"][k] = v
    if case == "overlap":
        live = native(12, session="multi", ordinal=3, append=uid(1002))
        src.rows.append(live)
        src.attempts = pair(live, 1)
    if "duplicate" in case:
        extra = native(6, session="multi", ordinal=4, batch=(1, 4))
        if case == "empty_duplicate":
            src.empty = [extra]
        else:
            src.rows.append(extra)
        if case == "restricted_duplicate":
            extra["tags"].append("#private")
    assert not units(src)
    assert not src.reads
    if case in ("empty", "excluded"):
        meta = src.snapshot().meta
        reason = "empty_part" if case == "empty" else "excluded_session_part"
        assert meta["counts"]["blocked"] == {reason: 3}
        assert meta["metrics"]["unlinked_empty_parents"] == 0


def test_legacy_dispute_survives_move_to_session_numbering():
    src = Source(*parts())
    snap = src.snapshot()
    _, state, _ = admit(snap.meta, {})
    d = next(iter(snap.meta["documents"].values()))
    # Simulate a v0.6.2 dispute recorded under a turn with no session keys.
    state["bindings"] = {}
    state["disputes"] = [d["turn_group"]]
    allowed, new, counts = admit(snap.meta, state)
    assert not allowed and d["group"] in new["disputes"]
    assert counts["blocked"]["conflicting_copy"] == 4


def test_duplicate_ordinal_in_another_turn_stays_vetoed_after_restart():
    src = Source(*parts())
    state = {}
    assert len(units(src, state)) == 4
    src.rows.append(native(5, session="multi", ordinal=2, batch=(1, 4)))
    assert not units(src, state)
    src.rows.pop()
    assert not units(src, json.loads(json.dumps(state)))


def test_user_defined_source_names_match_only_verified_data():
    rule = definition(
        name="custom",
        match={"source": "hermes:system.desk", "delivery": "backfill"},
        synthesis="turn",
    )
    rows = parts()
    snap = Snapshot(configured(rule), rows, [], [], [])
    assert {d["synthesis"] for d in snap.meta["documents"].values()} == {"turn"}
    assert len(admit(snap.meta, {})[0]) == 4
    renamed = configured(dict(rule, name="renamed"))
    assert renamed.sha256 != snap.meta["policy"]
    assert (
        Snapshot(renamed, rows, [], [], []).meta["documents"] == snap.meta["documents"]
    )
    for policy in (
        configured(rule, definition()),
        configured(
            definition(match={"source": "hermes:other", "delivery": "backfill"})
        ),
    ):
        missing = Snapshot(policy, rows, [], [], [])
        assert not missing.meta["documents"]
        assert missing.meta["counts"]["excluded"]["source_rule"] == 4
    for field in ("metadata", "parent_metadata"):
        rows[0][field]["source"] = "hermes:other"
    assert not admit(Snapshot(renamed, rows, [], [], []).meta, {})[0]


def test_numbering_scope_and_synthesis_do_not_control_each_other():
    rows = [native(i, session="x", ordinal=i, batch=(1, 1)) for i in (1, 2)]
    assert not units(Source(*rows))
    for synthesis in ("document", "turn"):
        cfg = configured(definition(completeness="turn", synthesis=synthesis))
        assert len(admit(Snapshot(cfg, rows, [], [], []).meta, {})[0]) == 2
        assert not admit(Snapshot(cfg, parts(), [], [], []).meta, {})[0]


def test_codex_rule_cannot_override_workspace_or_receipt():
    match = {"source": "codex:*", "delivery": "live", "workspace": "research"}
    cfg = configured(definition(match=match, completeness="turn"))
    live = codex(1)
    assert not admit(Snapshot(cfg, [live], [], [], []).meta, {})[0]
    assert len(admit(Snapshot(cfg, [live], [], pair(live, 1), []).meta, {})[0]) == 1
    assert not Snapshot(replace(cfg, projects={}), [live], [], pair(live, 1), []).meta[
        "documents"
    ]


@pytest.mark.parametrize(
    "entry",
    [
        definition(synthesis="session"),
        definition(completeness="document"),
        definition(
            completeness="session", match={"source": "codex:*", "delivery": "live"}
        ),
        definition(match={"source": "*", "delivery": "live"}),
        definition(
            match={"source": "hermes:*", "delivery": "backfill", "override": True}
        ),
        definition(untrusted=True),
        definition(name="../source"),
        definition(name=""),
        definition(match=None),
        None,
    ],
)
def test_invalid_rule_cannot_fall_back_to_defaults(entry):
    with pytest.raises(ValueError):
        configured(entry)
    with pytest.raises(ValueError):
        configured(definition(), definition())
    with pytest.raises(ValueError):
        configured()


def test_prior_physical_and_turn_claims_are_unchanged():
    rows = parts()
    old = Snapshot(configured(definition(completeness="turn")), rows, [], [], [])
    new = Snapshot(POLICY, rows, [], [], [])
    for k, d in old.meta["documents"].items():
        fresh = new.meta["documents"][k]
        assert d["claims"].items() <= fresh["claims"].items()
        assert d["group"] == fresh["turn_group"]
        assert all(d[f] == fresh[f] for f in ("key", "turn", "units", "native"))
    _, previous, _ = admit(old.meta, {})
    assert len(admit(new.meta, previous)[0]) == 4


def test_enrolled_writers_cannot_finish_each_others_backfill():
    from aclarai_hindsight.sources import sha

    policy = Policy.load(
        {
            "schema": 1,
            "bank": "sample",
            "projects": {},
            "profiles": [
                {
                    "machine": "desk",
                    "user": user,
                    "profile": "default",
                    "import": "role",
                }
                for user in ("alice", "bob")
            ],
        }
    )
    rows = parts((1, 2))
    for row, name in zip(rows, ("alice", "bob"), strict=True):
        row["document_id"] = (
            "hermes-"
            + sha("desk/" + name + "/default")[:32]
            + ":"
            + sha("import-" + name)
        )
    shot = Snapshot(policy, rows, [], [], [])
    assert not admit(shot.meta, {})[0]
    with pytest.raises(Unverified):
        shot.requested(shot.token, list(shot.mapping))


def test_reader_requires_matching_screened_protocol():
    meta = Source(*parts()).snapshot().meta
    with pytest.raises(Unverified):
        admit(dict(meta, schema=1), {})


@pytest.mark.parametrize("indices", [(1, 1, 1, 1), (1, 2, 3, 3)])
@pytest.mark.parametrize("empty", [True, False])
def test_denied_sibling_reason_also_applies_inside_its_turn(indices, empty):
    src = Source(*parts(indices))
    if empty:
        src.empty = [src.rows.pop()]
    else:
        src.rows[-1]["tags"].append("#private")
    reason = "empty_part" if empty else "excluded_session_part"
    meta = src.snapshot().meta
    assert meta["counts"]["blocked"] == {reason: 3}
    assert not units(src) and not src.reads


def test_join_retains_only_matching_campaign_member_revisions(monkeypatch):
    monkeypatch.setattr(
        "test_screening.POLICY", configured(definition(synthesis="turn"))
    )
    src = Source(*parts((1, 1, 2)))
    reader = src.reader({})

    def actions(jobs, history):
        payloads = [(e,) for e in reader.inventory().evidence]
        return reader.synthesis_groups(payloads, jobs, history)

    first = actions(set(), {})
    assert len(first) == 2
    ((parent, joined),) = (p for p in first if p[0].joined)
    assert len(joined) == 2 and not parent.turn_conflict
    history = {"initial": {"key": parent.key, "equivalent": parent.equivalent}}
    part = reader.proof(joined[:1])
    (conflict,) = (p for p, _ in actions({part.historical_id}, history) if p.joined)
    assert conflict.turn_conflict and conflict.campaign_members == ((part.equivalent,),)
    history["initial"]["campaign_members"] = conflict.campaign_members
    src.texts[joined[1].ref.unit_id] = ("A separate test lasted two days.", None)
    assert [p.turn_conflict for p, _ in actions(set(), history) if p.joined] == [True]
    src.texts[joined[0].ref.unit_id] = ("A separate test lasted three days.", None)
    assert not any(p.turn_conflict for p, _ in actions(set(), history))
