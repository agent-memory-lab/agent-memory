from experiments.public_longmemeval.v8_slot_binding_probe import relation, slot, _QUESTION


def test_same_slot_remains_mandatory():
    assert relation("What is my shoe size?", "user: My shoe size is 8.",
                    "user: My shoe size changed from 8 to 9.") == "same_slot"


def test_explicit_different_surface_field():
    assert relation("What is my shoe size?", "user: My shoe size is 8.",
                    "user: My shoe color changed from red to blue.") == "different_surface_field"


def test_ambiguous_alias_and_related_property_are_unresolved():
    for text in ("user: Alice's shoe size changed from 8 to 9.",
                 "user: My boot size changed from 8 to 9.",
                 "user: My shoe size changed from 8 to 9 if running.",
                 "user: Correction: it is 9.",
                 "user: My shoe color changed from red to blue. My shoe size is 9.",
                 "assistant: My shoe color changed from red to blue."):
        assert relation("What is my shoe size?", "user: My shoe size is 8.", text) == "unresolved"


def test_history_and_primary_mismatch_are_unresolved():
    assert slot("What was my shoe size?", _QUESTION) is None
    assert relation("What is my shoe size?", "user: My boot size is 8.",
                    "user: My shoe color changed from red to blue.") == "unresolved"
