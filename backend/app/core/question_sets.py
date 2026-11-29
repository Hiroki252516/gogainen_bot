STANDARD = "standard"
FOUR_TOPIC_V4_BANK_VERSION = "split-actions-four-topic-v4"
FOUR_TOPIC_BANK_VERSION = "split-actions-four-topic-v5"
ASSESSMENT_BANK_VERSIONS = {STANDARD: "split-actions-v5"}
ASSESSMENT_MODE_BANK_VERSIONS = {
    "application": "split-actions-v5",
    "basic_understanding": "split-actions-basic-v1",
    "four_topic_fundamentals": FOUR_TOPIC_BANK_VERSION,
}
ASSESSMENT_MODE_LABELS = {
    "application": "現行版（場面応用）",
    "basic_understanding": "基礎理解版",
    "four_topic_fundamentals": "4用語版",
}
LEARNING_CONTENT_VERSIONS = {STANDARD: 15}
ASSESSMENT_BANK_VERSION = ASSESSMENT_BANK_VERSIONS[STANDARD]
LEARNING_CONTENT_VERSION = LEARNING_CONTENT_VERSIONS[STANDARD]

# Historical standard banks remain available to restore saved test results.
HISTORICAL_ASSESSMENT_BANK_VERSIONS = {
    6: {STANDARD: "scenario-actions-v1"},
    7: {STANDARD: "scenario-actions-v1"},
    8: {STANDARD: "scenario-actions-v1"},
    9: {STANDARD: "scenario-actions-v2"},
    10: {STANDARD: "scenario-actions-v3"},
    11: {STANDARD: "scenario-actions-v4"},
    12: {STANDARD: "scenario-actions-v4"},
    13: {STANDARD: "scenario-actions-v4"},
    14: {STANDARD: "scenario-actions-v4"},
    15: {STANDARD: "scenario-actions-v4"},
    16: {STANDARD: "scenario-actions-v4"},
    17: {STANDARD: "scenario-actions-v4"},
    18: {STANDARD: "scenario-actions-v4"},
    19: {STANDARD: "scenario-actions-v5"},
    20: {STANDARD: "scenario-actions-v6"},
    21: {STANDARD: "scenario-actions-v6"},
    22: {STANDARD: "scenario-actions-v6"},
    23: {STANDARD: "scenario-actions-v7"},
    24: {STANDARD: "scenario-actions-v8"},
    25: {STANDARD: "scenario-actions-v9"},
    26: {STANDARD: "scenario-actions-v9"},
    27: {STANDARD: "split-actions-v1"},
    28: {STANDARD: "split-actions-v1"},
    29: {STANDARD: "split-actions-v1"},
    30: {STANDARD: "split-actions-v1"},
    31: {STANDARD: "split-actions-v1"},
    32: {STANDARD: "split-actions-v2"},
    33: {STANDARD: "split-actions-v3"},
    34: {STANDARD: "split-actions-v4"},
    35: {STANDARD: "split-actions-v5"},
    36: {STANDARD: "split-actions-v5"},
    37: {STANDARD: "split-actions-v5"},
    38: {STANDARD: "split-actions-v5"},
    39: {STANDARD: "split-actions-v5"},
    40: {STANDARD: "split-actions-v5"},
    41: {STANDARD: "split-actions-v5"},
    42: {STANDARD: "split-actions-v5"},
    43: {STANDARD: "split-actions-v5"},
    44: {STANDARD: "split-actions-v5"},
    45: {STANDARD: "split-actions-v5"},
}

# Version 41 was used by parallel protocols. Keep the v5 default for the two
# mainline protocols and restore the branch-specific v6 bank by protocol ID.
HISTORICAL_ASSESSMENT_BANK_PROTOCOL_VERSIONS = {
    # Spec 57 used bank v4 with the prior four-topic presurvey wording.
    (57, "experiment-plan-2026-11-14-four-topic-transformer-attention-ffn-m1-v1"): {
        STANDARD: "split-actions-four-topic-v4",
    },
    # Spec 56 retained the five-point presurvey and used four-topic bank v3.
    (56, "experiment-plan-2026-11-14-presurvey-understanding-five-point-v1"): {
        STANDARD: "split-actions-four-topic-v3",
    },
    # Spec 55 used four-topic bank v3 with the four-point presurvey.
    (55, "experiment-plan-2026-11-13-presurvey-ai-proficiency-examples-v1"): {
        STANDARD: "split-actions-four-topic-v3",
    },
    # Spec 54 unified the two spec-53 variants and still used bank v3.
    (54, "experiment-plan-2026-11-12-four-topic-instruction-tuning-perfect-test-early-exit-posttest-material-amount-clarity-removal-v1"): {
        STANDARD: "split-actions-four-topic-v3",
    },
    # Spec 53 has parallel protocol variants; preserve their fixed banks.
    (53, "experiment-plan-2026-11-12-four-topic-instruction-tuning-perfect-test-early-exit-posttest-material-amount-v1"): {
        STANDARD: "split-actions-four-topic-v3",
    },
    (53, "experiment-plan-2026-11-12-four-topic-instruction-tuning-posttest-material-amount-clarity-removal-v1"): {
        STANDARD: "split-actions-four-topic-v3",
    },
    # Spec 52 also has parallel protocol variants.
    (52, "experiment-plan-2026-11-12-perfect-test-early-exit-posttest-material-amount-v1"): {
        STANDARD: "split-actions-four-topic-v2",
    },
    (52, "experiment-plan-2026-11-12-four-topic-instruction-tuning-posttest-material-amount-v1"): {
        STANDARD: "split-actions-four-topic-v3",
    },
    (52, "experiment-plan-2026-11-12-posttest-system-clarity-removal-v1"): {
        STANDARD: "split-actions-four-topic-v2",
    },
    # Spec 51 had parallel protocol variants.
    (51, "experiment-plan-2026-11-12-perfect-test-early-exit-v1"): {
        STANDARD: "split-actions-four-topic-v2",
    },
    (51, "experiment-plan-2026-11-12-posttest-material-amount-wording-v1"): {
        STANDARD: "split-actions-four-topic-v2",
    },
    (51, "experiment-plan-2026-11-12-four-topic-instruction-tuning-terminology-v1"): {
        STANDARD: "split-actions-four-topic-v3",
    },
    # Spec 50 protocol variants retain their exact assessment banks.
    (50, "experiment-plan-2026-11-11-four-topic-finetuning-terminology-v1"): {
        STANDARD: "split-actions-four-topic-v2",
    },
    (50, "experiment-plan-2026-11-11-posttest-material-amount-wording-v1"): {
        STANDARD: "split-actions-four-topic-v1",
    },
    (50, "experiment-plan-2026-11-11-presurvey-finetuning-posttest-material-amount-v1"): {
        STANDARD: "split-actions-four-topic-v2",
    },
    (49, "experiment-plan-2026-11-10-posttest-five-point-evaluation-v1"): {
        STANDARD: "split-actions-four-topic-v1",
    },
    (41, "experiment-plan-2026-11-07-split-actions-v6-q1-only-v1"): {
        STANDARD: "split-actions-v6",
    },
    (44, "experiment-plan-2026-11-09-four-topic-foundation-v1"): {
        STANDARD: "split-actions-four-topic-v1",
    },
    (45, "experiment-plan-2026-11-09-four-topic-foundation-default-v1"): {
        STANDARD: "split-actions-four-topic-v1",
    },
    (45, "experiment-plan-2026-11-09-four-topic-two-retest-rounds-v1"): {
        STANDARD: "split-actions-v5",
    },
}


def _four_topic_bank_version(spec_version: int | None, protocol_id: str | None) -> str:
    protocol_banks = HISTORICAL_ASSESSMENT_BANK_PROTOCOL_VERSIONS.get((spec_version, protocol_id))
    if protocol_banks is not None:
        return protocol_banks[STANDARD]
    if spec_version is not None:
        if spec_version <= 49:
            return "split-actions-four-topic-v1"
        if spec_version <= 67:
            return FOUR_TOPIC_V4_BANK_VERSION
    return FOUR_TOPIC_BANK_VERSION


def historical_assessment_bank_versions_for(participant: object) -> dict[str, str] | None:
    if participant is None:
        return None
    if isinstance(participant, dict):
        experiment_spec_version = participant.get("experiment_spec_version")
        protocol_id = participant.get("protocol_id")
        test_content_mode = participant.get("test_content_mode")
    else:
        experiment_spec_version = getattr(participant, "experiment_spec_version", None)
        protocol_id = getattr(participant, "protocol_id", None)
        test_content_mode = getattr(participant, "test_content_mode", None)
    if test_content_mode is not None:
        if test_content_mode == "four_topic_fundamentals":
            return {STANDARD: _four_topic_bank_version(experiment_spec_version, protocol_id)}
        bank_version = ASSESSMENT_MODE_BANK_VERSIONS.get(test_content_mode)
        return {STANDARD: bank_version} if bank_version else None
    if experiment_spec_version is None:
        return None
    key = (experiment_spec_version, protocol_id)
    return HISTORICAL_ASSESSMENT_BANK_PROTOCOL_VERSIONS.get(
        key,
        HISTORICAL_ASSESSMENT_BANK_VERSIONS.get(experiment_spec_version),
    )


def assessment_bank_for_participant(participant: object) -> str:
    """Resolve a saved mode, allowing historical fallback only for legacy specs."""
    if isinstance(participant, dict):
        experiment_spec_version = participant.get("experiment_spec_version")
        protocol_id = participant.get("protocol_id")
        mode = participant.get("test_content_mode")
    else:
        experiment_spec_version = getattr(participant, "experiment_spec_version", None)
        protocol_id = getattr(participant, "protocol_id", None)
        mode = getattr(participant, "test_content_mode", None)
    if mode == "four_topic_fundamentals":
        return _four_topic_bank_version(experiment_spec_version, protocol_id)
    if mode in ASSESSMENT_MODE_BANK_VERSIONS:
        return ASSESSMENT_MODE_BANK_VERSIONS[mode]
    if experiment_spec_version is not None and experiment_spec_version <= 45:
        historical_banks = historical_assessment_bank_versions_for(participant)
        if historical_banks is not None:
            return historical_banks[STANDARD]
    raise ValueError("participant has no supported test content mode")


def assessment_construct_key(term_slug: str, phase: str, *, bank_version: str | None = None) -> str:
    bank = bank_version or ASSESSMENT_BANK_VERSION
    is_split_bank = bank.startswith("split-actions-")
    final_prefix = "final_test_" if phase == "final_test" and not is_split_bank else ""
    return f"{term_slug}_{final_prefix}{bank}"
