"""Synthetic, offline tests of document and fact identity policy."""

from dataclasses import replace

import pytest
from aclarai_contracts import Hold, Inventory, Scope, to_dict

from aclarai_hindsight.continuity import can_supersede, classify, equivalent
from aclarai_hindsight.native import evidence

SCOPE = Scope("hindsight", "lab", ("trial",))


def fact(unit="old", **fields):
    return evidence(
        SCOPE,
        {
            "id": unit,
            "state": "valid",
            "type": "world",
            "document_id": "doc",
            "text": "The gate opened.",
            "context": "During a test.",
            "tags": ["trial"],
            **fields,
        },
    )


def proven(before, after):
    return classify(
        (before,), (after,), {before.ref: "occurrence"}, {after.ref: "occurrence"}
    )


def test_full_document_replacement_does_not_assert_fact_continuity():
    old = frozenset({("doc", "old"), ("doc", "other")})
    new = fact("new", type="experience", text="The gate stayed shut.")
    inv = Inventory(SCOPE, (new,))
    assert can_supersede("doc", old, (new,), inv)
    assert not classify((fact(), fact("other")), (new,), {}, {})
    assert not can_supersede(
        "doc", old, (new, fact()), replace(inv, evidence=(new, fact()))
    )
    assert not can_supersede("doc", old, (), Inventory(SCOPE, ()))
    for dependencies in (set(), {("doc", "doc")}, {("wrong", "other")}):
        assert not can_supersede("doc", frozenset(dependencies), (new,), inv)
    for blocked in (
        replace(inv, holds=(Hold("unrelated", "inactive citation"),)),
        replace(inv, complete=False),
        replace(inv, scope=Scope("hindsight", "other")),
    ):
        assert not can_supersede("doc", old, (new,), blocked)


@pytest.mark.parametrize("kind", ["world", "experience"])
def test_only_native_consolidation_bookkeeping_can_change(kind):
    before = fact(type=kind, consolidated_at="then")
    after = fact("new", type=kind, consolidation_failed_at="now")
    snapshot = to_dict(before)
    assert before.ref.revision != after.ref.revision
    assert equivalent(before, after)
    assert proven(before, after) == {(before.ref, after.ref): "same"}
    assert to_dict(before) == snapshot


def test_proof_must_be_external_and_bound_to_both_exact_references():
    fields = {
        "chunk_id": "shared",
        "tags": ["trial", "occurrence:123"],
        "metadata": {"occurrence": "123", "start": 4, "end": 15},
    }
    before, after = fact(**fields), fact("new", **fields)
    a, b = before.ref, after.ref
    for old, new in (
        ({}, {}),
        ({a: "123"}, {}),
        ({replace(a, revision="stale"): "123"}, {b: "123"}),
        ({a: "123"}, {replace(b, start=0, end=5): "123"}),
        ({a: "123"}, {b: "123 "}),
        ({a: " "}, {b: " "}),
        ({a: 123}, {b: 123}),
    ):
        assert classify((before,), (after,), old, new) == {(a, b): "candidate"}


def test_changed_support_cannot_be_confirmed_as_same_even_with_proof():
    before = fact(metadata={"flag": False})
    new = fact("new", metadata={"flag": False})
    for after in (
        replace(new, text=new.text.lower()),
        replace(new, conditions="Elsewhere."),
        replace(new, observed_at="later"),
        replace(new, tags=("extra", "trial")),
        replace(new, metadata={**new.metadata, "consolidated_at": "not native"}),
        fact("new", metadata={"flag": 0}),
        fact("new", metadata={"flag": False, "consolidated_at": "nested"}),
        fact("new", metadata={"flag": False}, chunk_id="another"),
        fact("new", metadata={"flag": False}, edited_at="later"),
        fact("new", metadata={"flag": False}, type="experience"),
    ):
        assert not equivalent(before, after)
        assert proven(before, after) == {(before.ref, after.ref): "candidate"}


def test_unscoped_or_unsafe_records_never_participate():
    before, new = fact(), fact("new")
    for item in (
        replace(new, ref=replace(new.ref, start=0, end=4)),
        replace(new, ref=replace(new.ref, scope=Scope("hindsight", "other"))),
        replace(new, ref=replace(new.ref, scope=Scope("hindsight", "lab"))),
        replace(new, ref=replace(new.ref, scope=Scope("other", "lab"))),
        replace(new, tags=()),
        replace(new, sources=(before.ref,)),
        replace(new, kind="observation"),
        replace(new, metadata={"hindsight": {"type": "observation"}}),
        replace(new, metadata={}),
        replace(new, valid=False),
        fact("new", document_id=None),
        fact("new", document_id="other"),
    ):
        assert not equivalent(before, item)
        assert not proven(before, item)
        assert not proven(item, before)
        old = frozenset({("doc", "old")})
        assert not can_supersede("doc", old, (item,), Inventory(SCOPE, (item,)))


def test_survivors_count_toward_text_and_proof_uniqueness():
    before, after = fact(), fact("new")
    for survivor, proof in (
        (fact("kept"), "distinct"),
        (fact("kept", text="Another claim."), "shared"),
    ):
        revised = replace(survivor, ref=replace(survivor.ref, revision="next"))
        result = classify(
            (before, survivor),
            (revised, after),
            {before.ref: "shared", survivor.ref: proof},
            {after.ref: "shared", revised.ref: proof},
        )
        assert result == {(before.ref, after.ref): "candidate"}
        assert not proven(survivor, revised)


def test_classification_is_per_occurrence_and_independent_of_order():
    a, b = fact("a"), fact("b", text="Another claim.")
    c, d = fact("c"), fact("d", text=b.text, context="Elsewhere.")
    kept = fact("survivor", text="Separate claim.")
    for old, new in (((a, b, kept), (kept, d, c)), ((kept, b, a), (c, d, kept))):
        assert classify(old, new, {a.ref: "one"}, {c.ref: "one"}) == {
            (a.ref, c.ref): "same",
            (b.ref, d.ref): "candidate",
        }
        assert classify(old, new, {a.ref: "one", b.ref: "one"}, {c.ref: "one"}) == {
            (a.ref, c.ref): "candidate",
            (b.ref, d.ref): "candidate",
        }


def test_do_not_guess_among_duplicate_occurrences_splits_or_merges():
    old = tuple(fact(f"old{i}") for i in range(1000))
    new = tuple(fact(f"new{i}") for i in range(1000))
    for left, right in (
        (old, new),
        (old, new[:1]),
        (old[:1], new),
        (old[:1] * 2, new[:1]),
        ((), new),
        (old, ()),
    ):
        assert classify(left, right, {}, {}) == {}
    # Even when external proof disambiguates individual pairs, repeated text
    # can only be offered for review. No arbitrary pairing of the remainder.
    assert classify(old, new, {old[1].ref: "one"}, {new[2].ref: "one"}) == {
        (old[1].ref, new[2].ref): "candidate"
    }


def test_unique_proof_pairs_take_precedence_over_conflicting_text_suggestions():
    a, b = fact("a"), fact("b", text="Another claim.")
    c, d = fact("c"), fact("d", text=b.text)
    assert classify((a, b), (d, c), {a.ref: "one"}, {d.ref: "one"}) == {
        (a.ref, d.ref): "candidate"
    }
