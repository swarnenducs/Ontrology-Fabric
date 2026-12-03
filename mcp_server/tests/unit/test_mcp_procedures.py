"""execute_documented_procedure and describe_object (fabric_mcp/tools/): allowlist, documented signatures,
bound parameters, UNAVAILABLE_LOCALLY, NOT_DOCUMENTED. No database: a fake engine records what would run."""
from __future__ import annotations

import dataclasses
from datetime import date
from decimal import Decimal

import pytest

from fabric_mcp.config import Settings
from fabric_mcp.ontology.loader import Ontology, get_ontology
from fabric_mcp.ontology.models import ProcedureParameter, ProcedureSignature
from fabric_mcp.tools.describe import describe_object
from fabric_mcp.tools.procedures import ParameterError, convert, execute_documented_procedure

pytestmark = [pytest.mark.env_local, pytest.mark.gate_pr]

PROC = "dbo.usp_CPQ_DiscountComparison"
SIGNATURE = ProcedureSignature(evidence="test!A1:B3", parameters=[
    ProcedureParameter(name="AGREEMENT_NUM", type="varchar(10)"),
    ProcedureParameter(name="DISCOUNT_PCT", type="decimal(5,2)"),
    ProcedureParameter(name="AS_OF", type="date"),
])


class FakeCursor:
    def __init__(self, sets):
        self.sets, self.i, self.executed = sets, 0, None

    def execute(self, statement, values):
        self.executed = (statement, values)

    @property
    def description(self):
        cols = self.sets[self.i][0]
        return [(c,) for c in cols] if cols else None

    def fetchmany(self, n):
        return self.sets[self.i][1][:n]

    def nextset(self):
        self.i += 1
        return self.i < len(self.sets)


class FakeRaw:
    def __init__(self, cursor):
        self.cur, self.rolled_back, self.closed, self.timeout = cursor, False, False, None

    def cursor(self):
        return self.cur

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


class FakeEngine:
    def __init__(self, sets=None, error: Exception | None = None):
        self.raw = FakeRaw(FakeCursor(sets or [(["X"], [(1,)])]))
        self.error = error

    def raw_connection(self):
        if self.error:
            raise self.error
        return self.raw


@pytest.fixture(scope="module")
def onto() -> Ontology:
    return get_ontology()


@pytest.fixture
def documented(onto: Ontology) -> Ontology:
    """The real ontology plus one documented signature (the workbook is not available yet)."""
    sigs = onto.procedure_signatures.model_copy(update={"procedures": {PROC: SIGNATURE}})
    return dataclasses.replace(onto, procedure_signatures=sigs, executable_procedures=frozenset({PROC}))


GOOD = {"AGREEMENT_NUM": "0000012345", "DISCOUNT_PCT": "2.50", "AS_OF": "2026-10-19"}


def test_unknown_procedure_is_not_documented(local_settings: Settings, onto: Ontology) -> None:
    out = execute_documented_procedure("dbo.usp_DropEverything", {}, settings=local_settings, onto=onto)
    assert out.status == "not_documented" and "NOT_DOCUMENTED" in out.message


def test_documented_procedure_is_unavailable_locally(local_settings: Settings, documented: Ontology) -> None:
    engine = FakeEngine()
    out = execute_documented_procedure(PROC, GOOD, settings=local_settings, onto=documented, engine=engine)
    assert out.status == "unavailable_locally" and "UNAVAILABLE_LOCALLY" in out.message
    assert engine.raw.cur.executed is None


def test_missing_signature_is_not_documented_in_azure(azure_settings: Settings, onto: Ontology) -> None:
    engine = FakeEngine()
    out = execute_documented_procedure(PROC, GOOD, settings=azure_settings, onto=onto, engine=engine)
    assert out.status == "not_documented" and "procedure_signatures.yml" in out.message
    assert engine.raw.cur.executed is None


def test_runs_with_bound_parameters_and_rolls_back(azure_settings: Settings, documented: Ontology) -> None:
    engine = FakeEngine(sets=[(None, []), (["PRODUCT", "PRICE"], [("p1", Decimal("12.50")), ("p2", None)]),
                              (["N"], [(2,)])])
    out = execute_documented_procedure(PROC.upper(), {"@agreement_num": "0000012345", "DISCOUNT_PCT": 2.5,
                                                      "AS_OF": "2026-10-19"},
                                       settings=azure_settings, onto=documented, engine=engine)
    assert out.status == "ok" and out.procedure == PROC and out.data_mode == "fabric"
    statement, values = engine.raw.cur.executed
    assert statement == ("SET NOCOUNT ON; EXEC [dbo].[usp_CPQ_DiscountComparison] "
                         "@AGREEMENT_NUM = ?, @DISCOUNT_PCT = ?, @AS_OF = ?")
    assert values == ["0000012345", Decimal("2.5"), date(2026, 10, 19)]
    assert "0000012345" not in statement  # values are bound, never in the SQL text
    assert [s.columns for s in out.result_sets] == [["PRODUCT", "PRICE"], ["N"]]
    assert out.result_sets[0].rows == [["p1", 12.5], ["p2", None]]
    assert engine.raw.rolled_back and engine.raw.closed and engine.raw.timeout == azure_settings.QUERY_TIMEOUT_S


@pytest.mark.parametrize("params, field, value", [
    ({k: v for k, v in GOOD.items() if k != "AS_OF"}, "missing", ["AS_OF"]),
    ({**GOOD, "EXTRA": 1}, "unknown", ["EXTRA"]),
])
def test_parameters_must_be_exactly_the_documented_ones(azure_settings, documented, params, field, value) -> None:
    engine = FakeEngine()
    out = execute_documented_procedure(PROC, params, settings=azure_settings, onto=documented, engine=engine)
    assert out.status == "invalid_parameters" and getattr(out, field) == value
    assert engine.raw.cur.executed is None


@pytest.mark.parametrize("bad", [
    {"AGREEMENT_NUM": "x" * 11}, {"DISCOUNT_PCT": "2.555"}, {"DISCOUNT_PCT": "1000"}, {"DISCOUNT_PCT": "abc"},
    {"AS_OF": "19/10/2026"}, {"AGREEMENT_NUM": "1'; DROP TABLE x--" * 1},
])
def test_bad_values_never_run(azure_settings, documented, bad) -> None:
    engine = FakeEngine()
    out = execute_documented_procedure(PROC, {**GOOD, **bad}, settings=azure_settings, onto=documented, engine=engine)
    assert out.status == "invalid_parameters" and out.message
    assert engine.raw.cur.executed is None


def test_driver_errors_become_a_status(azure_settings, documented) -> None:
    out = execute_documented_procedure(PROC, GOOD, settings=azure_settings, onto=documented,
                                       engine=FakeEngine(error=RuntimeError("Query timeout expired")))
    assert out.status == "timeout"
    out = execute_documented_procedure(PROC, GOOD, settings=azure_settings, onto=documented,
                                       engine=FakeEngine(error=RuntimeError("login failed")))
    assert out.status == "error"


def test_output_parameters_are_refused(azure_settings, documented) -> None:
    sig = SIGNATURE.model_copy(update={"parameters": [ProcedureParameter(name="OUT_X", type="int", direction="out")]})
    onto = dataclasses.replace(documented, procedure_signatures=documented.procedure_signatures.model_copy(
        update={"procedures": {PROC: sig}}))
    assert execute_documented_procedure(PROC, {}, settings=azure_settings, onto=onto,
                                        engine=FakeEngine()).status == "not_documented"


@pytest.mark.parametrize("type_, value, expected", [
    ("int", "42", 42), ("bigint", 7, 7), ("bit", "true", True), ("bit", 0, False),
    ("decimal(18,6)", 1.25, Decimal("1.25")), ("numeric(5,2)", "-999.99", Decimal("-999.99")),
    ("nvarchar(max)", "long", "long"), ("char(3)", 123, "123"), ("datetime2", "2026-10-19T10:00:00", None),
    ("float", "1e3", 1000.0), ("varchar(5)", None, None),
])
def test_convert_accepts(type_: str, value, expected) -> None:
    out = convert(ProcedureParameter(name="P", type=type_), value)
    if expected is not None or value is None:
        assert out == expected
    else:
        assert out.year == 2026


@pytest.mark.parametrize("type_, value", [
    ("int", True), ("int", "1.5"), ("tinyint", 256), ("bit", "yes"), ("decimal(5,2)", float("nan")),
    ("varchar(2)", "abc"), ("varchar(10)", 1.5), ("xml", "<a/>"), ("geography", "POINT(1 1)"), ("date", "tomorrow"),
])
def test_convert_rejects(type_: str, value) -> None:
    with pytest.raises(ParameterError):
        convert(ProcedureParameter(name="P", type=type_), value)


# --------------------------------------------------------------------------- describe_object


@pytest.mark.parametrize("name, kind, obj", [
    ("ZBGP", "condition_code", "dbo.fact_agreement_item"),
    ("zbpr", "condition_code", "dbo.fact_agreement_item"),
    ("fact_agreement_item", "entity", "dbo.fact_agreement_item"),
    ("AgreementItem", "entity", "dbo.fact_agreement_item"),
    ("dbo.vw_base6_price", "view", "dbo.vw_base6_price"),
    ("vw_base6_price", "view", "dbo.vw_base6_price"),
    (PROC, "procedure", PROC),
    ("AGREEMENT_DERIVED_EA_AMOUNT", "column", "dbo.fact_agreement_item"),
    ("last_12_months_revenue", "metric", None),
    ("COT", "term", "dbo.dim_membership"),
])
def test_describe_object(onto: Ontology, name: str, kind: str, obj: str | None) -> None:
    out = describe_object(onto, name)
    assert out.status == "ok" and (kind, obj) in {(m.kind, m.object) for m in out.matches}, out


def test_describe_condition_code_meaning(onto: Ontology) -> None:
    (m,) = describe_object(onto, "ZBGP").matches
    assert m.definition["meaning"] == onto.condition_code_index["ZBGP"].meaning


def test_describe_flags_what_cannot_be_used_yet(onto: Ontology) -> None:
    view = describe_object(onto, "dbo.vw_base6_price").matches[0].definition
    assert view["queryable"] is False and "workbook" in view["note"]
    proc = describe_object(onto, PROC).matches[0].definition
    assert proc["executable"] is False and "workbook" in proc["note"]


@pytest.mark.parametrize("name", ["churn rate", "dim_agreement_item", "dbo.fact_secret", "ZBZZ"])
def test_describe_unknown_is_not_documented(onto: Ontology, name: str) -> None:
    out = describe_object(onto, name)
    assert out.status == "not_documented" and out.matches == [] and "NOT_DOCUMENTED" in out.message
