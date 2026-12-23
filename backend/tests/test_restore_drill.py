import pytest

from backend.ops.restore_drill import restored_form, schema_differences

# Definitions as PostgreSQL 18 printed them before and after the staging restore drill.
CHECK = (
    "CHECK (((actual_cost_usd IS NOT NULL) = ((status)::text = ANY ((ARRAY['settled'::character "
    "varying, 'reconciled'::character varying])::text[]))))"
)
RESTORED_CHECK = (
    "CHECK (((actual_cost_usd IS NOT NULL) = ((status)::text = ANY (ARRAY[('settled'::character "
    "varying)::text, ('reconciled'::character varying)::text]))))"
)
NOT_IN = (
    "CHECK ((((status)::text <> ALL ((ARRAY['dispatched'::character varying, 'settled'::character "
    "varying])::text[])) OR (dispatched_at IS NOT NULL)))"
)
RESTORED_NOT_IN = (
    "CHECK ((((status)::text <> ALL (ARRAY[('dispatched'::character varying)::text, "
    "('settled'::character varying)::text])) OR (dispatched_at IS NOT NULL)))"
)
INDEX = (
    "CREATE INDEX ix_provider_calls_active_lease ON public.provider_calls USING btree "
    "(lease_expires_at) WHERE ((status)::text = ANY ((ARRAY['reserved'::character varying, "
    "'dispatched'::character varying])::text[]))"
)
RESTORED_INDEX = (
    "CREATE INDEX ix_provider_calls_active_lease ON public.provider_calls USING btree "
    "(lease_expires_at) WHERE ((status)::text = ANY (ARRAY[('reserved'::character varying)::text, "
    "('dispatched'::character varying)::text]))"
)


@pytest.mark.parametrize(
    ("source", "restored"),
    [
        (CHECK, RESTORED_CHECK),
        (NOT_IN, RESTORED_NOT_IN),
        (INDEX, RESTORED_INDEX),
        (
            "CHECK ((note)::text = ANY ((ARRAY['a, b'::character varying, 'it''s'::character "
            "varying, ''::character varying])::text[]))",
            "CHECK ((note)::text = ANY (ARRAY[('a, b'::character varying)::text, ('it''s'::"
            "character varying)::text, (''::character varying)::text]))",
        ),
    ],
)
def test_the_form_a_restore_produces_compares_equal(source: str, restored: str) -> None:
    assert restored_form(source) == restored
    # Already in restored form: unchanged, so a second restore compares equal too.
    assert restored_form(restored) == restored


@pytest.mark.parametrize(
    ("original", "changed"),
    [
        # Operator precedence: the old comparison removed every parenthesis.
        ("CHECK (((a > 0) OR (b > 0)) AND (c > 0))", "CHECK ((a > 0) OR ((b > 0) AND (c > 0)))"),
        ("CHECK (((reserved - actual) - fee) >= 0)", "CHECK ((reserved - (actual - fee)) >= 0)"),
        # Casts: the old comparison removed every cast.
        ("CHECK ((amount)::numeric(18,8) > 0)", "CHECK ((amount)::numeric(10,2) > 0)"),
        (CHECK, CHECK.replace("(status)::text", "(status)::character varying")),
        (CHECK, CHECK.replace("])::text[]", "])::character varying[]")),
        (CHECK, CHECK.replace("'settled'::character varying", "'settled'::text")),
        # Constraint semantics.
        (CHECK, CHECK.replace("'reconciled'", "'released'")),
        (CHECK, CHECK.replace(", 'reconciled'::character varying", "")),
        (NOT_IN, NOT_IN.replace("<> ALL", "= ANY")),
        (CHECK, CHECK.replace("IS NOT NULL", "IS NULL")),
        (CHECK, CHECK + " NOT VALID"),
        (INDEX, INDEX.replace("CREATE INDEX", "CREATE UNIQUE INDEX")),
        (INDEX, INDEX.replace("'dispatched'", "'settled'")),
    ],
)
def test_meaningful_differences_are_still_reported(original: str, changed: str) -> None:
    assert changed != original
    assert restored_form(changed) != restored_form(original)


def test_differences_name_the_changed_definitions() -> None:
    expected = [
        "column|provider_calls.actual_cost_usd|numeric(24,12) NULL",
        f"constraint|provider_calls.ck_provider_calls_actual|{RESTORED_CHECK}",
        f"index|provider_calls.ix_provider_calls_active_lease|{RESTORED_INDEX}",
    ]
    actual = [
        "column|provider_calls.actual_cost_usd|numeric(18,8) NULL",
        f"constraint|provider_calls.ck_provider_calls_actual|{RESTORED_CHECK}",
    ]
    assert schema_differences(expected, actual) == [
        "provider_calls.actual_cost_usd",
        "provider_calls.ix_provider_calls_active_lease",
    ]
    assert schema_differences(expected, list(reversed(expected))) == []
