"""Evidence points for a completed SQL answer, not a probability of correctness."""


def confidence_fields(state: dict) -> dict:
    result = state.get("result") or {}
    if result.get("kind") != "query" or not result.get("sql"):
        return {}
    context = state.get("mcp_context") or {}
    grounding = state.get("grounding") or {}
    generation = state.get("generation") or {}
    validation = state.get("validation") or {}
    review = state.get("review") or {}
    actual = set(result.get("objects") or [])
    documented = {e.get("object") for e in context.get("entities", [])}
    documented.update(v.get("view") for v in context.get("views", []) if v.get("queryable"))
    expected = set(grounding.get("objects") or [])
    mapped = bool(actual) and actual <= documented
    matched = grounding.get("status") == "ok" and bool(expected) and expected <= actual
    terms = grounding.get("business_terms") or []
    term_score = min((t["confidence"] if t.get("mapped_to") else 0 for t in terms), default=0)
    valid = validation.get("status") == "ok" and not validation.get("errors")
    warnings = validation.get("warnings") or result.get("warnings")
    rules = set(grounding.get("rules_applied") or [])
    known = {r["id"] for r in context.get("semantic_rules", [])}
    supported = rules & known & set(generation.get("rules_applied") or [])
    passed = review.get("source") == "model" and review.get("answers_question") is True
    caution = review.get("caution") or review.get("answers_question") is False
    points = {
        "ontology_mapping": round(30 * len(actual & documented) / len(actual)) if actual else 0,
        "intent_understanding": 10 + round(10 * term_score) if matched and not caution else 0,
        "sql_validation": (15 if warnings else 20) if valid else 0,
        "business_rules": round(15 * len(supported) / len(rules)) if rules and valid else 0,
        "result_validation": 15 if passed and not caution and not result.get("truncated") else 0,
    }
    notes = []
    if not mapped:
        notes.append("Some data sources could not be matched to the ontology.")
    if not matched or not terms:
        notes.append("The question and its business terms were not fully matched.")
    if not valid or warnings:
        notes.append("A clean SQL validation was not recorded.")
    if not rules or supported != rules:
        notes.append("Business rule references were missing or incomplete.")
    if caution:
        notes.append("The result review raised concerns. Check the answer before using it.")
    elif not passed:
        notes.append("No completed result review was recorded.")
    if result.get("truncated"):
        notes.append("The query reached the row limit.")
    score = sum(points.values())
    return {"confidence_score": score, "confidence_level": "high" if score >= 90 else "moderate" if score >= 70 else "low",
            "confidence_breakdown": points, "confidence_notes": notes}
