import pytest

from nl2sql_api.graph.confidence import confidence_fields

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]


def query():
    return dict(result=dict(kind="query", sql="SELECT amount FROM sales", objects=["sales"]),
                mcp_context=dict(entities=[dict(object="sales")], semantic_rules=[dict(id="R1")]),
                grounding=dict(status="ok", objects=["sales"], rules_applied=["R1"],
                               business_terms=[dict(mapped_to="amount", confidence=.8)]),
                validation=dict(status="ok"), generation=dict(rules_applied=["R1"]),
                review=dict(source="model", answers_question=True))


def test_evidence():
    state = query()
    fields = confidence_fields(state)
    assert fields["confidence_score"] == sum(fields["confidence_breakdown"].values()) == 98
    assert fields["confidence_level"] == "high"
    state["review"] = dict(source="skipped", answers_question=True)
    assert confidence_fields(state)["confidence_score"] == 83
    state["review"] = dict(source="model", answers_question=False, caution=True)
    assert confidence_fields(state)["confidence_level"] == "low"
    assert not confidence_fields({})


def test_missing_evidence():
    state = query()
    state["result"]["truncated"] = True
    state["generation"]["rules_applied"] = ["other"]
    assert confidence_fields(state)["confidence_score"] == 68
    state["validation"] = None
    state["result"]["objects"] = ["unknown"]
    assert confidence_fields(state)["confidence_score"] == 0
