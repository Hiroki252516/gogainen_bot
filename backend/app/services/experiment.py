from __future__ import annotations

import asyncio
import csv
import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import case, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.codex_app_server_backend import CodexAppServerError
from app.ai.backend import strategy_for
from app.ai.factory import get_ai_backend
from app.ai.interaction_history import SHARED_QUESTION_ROUTE_VERSION, interaction_history_audit, project_model_payload
from app.ai.mandatory_elements import (
    MANDATORY_MISCONCEPTION_TYPES,
    expected_mandatory_type,
    mandatory_element_requirements,
    validate_mandatory_elements,
)
from app.ai.misconception_taxonomy import TAXONOMY_VERSION, taxonomy_for_prompt
from app.ai.material_structure import validate_material_structure
from app.ai.teaching_contract import (
    PROMPT_CONTRACT_VERSION,
    validate_tutoring_material_safety,
    validate_teaching_contract,
    tutoring_material_length_metrics,
)
from app.core.config import get_settings
from app.core.experiment_spec import (
    CURRENT_EXPERIMENT_SPEC_VERSION,
    CURRENT_PROTOCOL_ID,
    SPEC67_FOUR_TOPIC_V4_PROTOCOL,
    MAX_POST_PRETEST_TESTS,
    MAX_LEARNING_CONFIRMATION_ATTEMPTS,
    assert_current_experiment,
    can_resume,
    is_current_registration,
    participant_code_for_record,
)
from app.services.first_question_only import enabled as first_question_enabled, question_numbers
from app.services.research_protocol import (
    SURVEY_VERSION,
    validate_presurvey_payload,
    validate_survey_for_participant,
)
from app.services.hypothesis_metrics import (
    METRICS_CSV_COLUMNS,
    METRICS_VERSION,
    current_metrics,
    group_metrics,
    metrics_eligible,
    metrics_export_rows,
    participant_metrics,
    write_metrics_csv,
)
from app.services.excel_export import write_xlsx
from app.core.runtime_config import (
    STUDY_MODEL,
    STUDY_REASONING_EFFORT,
    current_ai_runtime_settings,
)
from app.core.question_sets import (
    ASSESSMENT_BANK_VERSIONS,
    HISTORICAL_ASSESSMENT_BANK_VERSIONS,
    HISTORICAL_ASSESSMENT_BANK_PROTOCOL_VERSIONS,
    LEARNING_CONTENT_VERSION,
    assessment_construct_key,
    assessment_bank_for_participant,
    historical_assessment_bank_versions_for,
)
from app.services.test_content_mode import (
    FOUR_TOPIC_FUNDAMENTALS,
    mode_label as test_content_mode_label,
    participant_mode as participant_test_content_mode,
)
from app.services.split_assessment import (
    uses_split,
    primary_type,
    learning_spec as split_learning_spec,
    validate_confirmation,
    generation_scope,
    parse_split_variant,
    split_questions_for_attempts,
    split_item_keys,
    require_confirmation_spec,
)
from app.services.learning_glossary import glossary_reference, glossary_snapshot, public_glossary
from app.services.learning_material_glossary_mode import normalize_mode as normalize_learning_material_glossary_mode
from app.services.learning_material_glossary_mode import INTEGRATED_MATERIAL
from app.db.session import SessionLocal
from app.rag.retriever import retrieve_rag_context
from app.seed.content_loader import (
    ASSESSMENT_VARIANT_COUNTS,
    FOUR_TOPIC_TERM_SLUGS,
    LEARNING_SESSION_VARIANT_COUNT,
    content_term,
    four_topic_terms,
    learning_question_spec,
    load_content,
    teaching_target_for_option,
)
from app.models import (
    AICallLog,
    AuditEvent,
    Attempt,
    EvaluationSummary,
    ExportJob,
    IdempotencyRecord,
    LearnerState,
    Participant,
    ParticipantSession,
    ParticipantSurvey,
    Question,
    QuestionDisplayOrder,
    QuestionOption,
    RecurrenceEvent,
    Term,
    TermAssignment,
    TutorSession,
    TutorTurn,
    new_id,
    now,
)
from app.services.idempotency import idempotency_error, run_idempotent
from app.services.legacy_logs import legacy_fields, legacy_selected_option_body, legacy_turn_answer_rows
from app.services.interaction_history import build_interaction_history
from app.services.option_order import (
    assessment_bank_index,
    current_option_order_mode,
    learning_bank_index,
    present_options,
)
from app.services.tutor_prefetch import PrefetchHandle


PRETEST_TERM_ORDER = {
    term["slug"]: index for index, term in enumerate(load_content()["terms"])
}
PRETEST_TERM_SLUGS = set(PRETEST_TERM_ORDER)
LEARNING_STAGE_LABELS = {
    "enrichment": "豊富化",
    "conceptual_change": "概念変化",
    "final_feedback": "教材フィードバック",
}


def _test_term_catalog(participant: Participant) -> list[dict[str, Any]]:
    if participant_test_content_mode(participant) == "four_topic_fundamentals":
        return list(four_topic_terms())
    return list(load_content()["terms"])


def _test_term_slugs(participant: Participant) -> set[str]:
    return {term["slug"] for term in _test_term_catalog(participant)}


def _test_term_order(participant: Participant) -> dict[str, int]:
    return {term["slug"]: index for index, term in enumerate(_test_term_catalog(participant))}
TEST_PHASES = {"pretest", "retest", "final_test"}
ATTEMPT_PHASES = TEST_PHASES
FINAL_TEST_NOT_AVAILABLE_DETAIL = "この参加者は最終テスト対象ではありません。"
RETEST_ALLOWED_STEPS = {"learning_targets", "retest"}
LEARNING_ALLOWED_STEPS = {"learning_targets"}
RETEST_NOT_AVAILABLE_DETAIL = "この参加者は再テスト対象ではありません。"
LEARNING_NOT_AVAILABLE_DETAIL = "この参加者は学習セッション対象ではありません。"
EXPERIMENT_FINISHED_DETAIL = "この実験は終了しています。"
# Material contract validation allows at most two total generation attempts.
MANDATORY_ELEMENT_MAX_ATTEMPTS = 2
PREFETCH_STATES = {"pending", "generating", "ready", "consumed", "failed", "discarded"}
PREFETCH_WAITING_STATES = {"pending", "generating", "ready"}


@dataclass
class TutorTurnGenerationPlan:
    session_id: str
    participant_id: str
    group_condition: str
    turn_index: int
    learner_prompt: str
    practice_question: dict[str, Any]
    position: dict[str, Any]
    payload: dict[str, Any]
    forbidden_material: list[str]
    generation_origin: str
    prefetch_audit: dict[str, Any] | None
    learning_content_version: int


def _commit(db: Session) -> None:
    """Commit normally, or flush when an idempotent route owns the transaction."""
    if db.info.get("defer_commits"):
        db.flush()
    else:
        db.commit()


def _component_terms(term_slug: str, term_label: str) -> list[str]:
    try:
        return list(content_term(term_slug).get("component_terms") or [term_label])
    except StopIteration:
        return [term_label]


def _learning_question_spec(
    term_slug: str,
    learning_stage: str,
    variant_index: int = 1,
    *, content_version: int | None = None,
) -> dict[str, Any]:
    try:
        return learning_question_spec(term_slug, learning_stage, variant_index, content_version=content_version)
    except (KeyError, StopIteration, ValueError) as exc:
        raise HTTPException(status_code=400, detail="fixed learning question not found") from exc


def _public_learning_options(
    spec: dict[str, Any],
    participant: Participant,
    term_slug: str,
    learning_stage: str,
    variant_index: int,
) -> list[dict[str, Any]]:
    return present_options(
        spec["options"],
        mode=participant.option_order_mode,
        bank="learning",
        item_index=learning_bank_index(term_slug, learning_stage, variant_index),
    )


def _selection_constraints(question_type: str | None, option_count: int) -> dict[str, Any]:
    if question_type == "split_single" and option_count in {4, 6}:
        return {"selection_mode": "single", "min_selections": 1, "max_selections": 1}
    if question_type and "multi_select" in question_type:
        return {"selection_mode": "multiple", "min_selections": 3, "max_selections": 3}
    raise HTTPException(status_code=400, detail="unsupported question type")


def _learning_option_meta(spec: dict[str, Any], option_id: str | None) -> dict[str, Any] | None:
    if not option_id:
        return None
    return next((option for option in spec["options"] if option["option_id"] == option_id), None)


def _selected_learning_options(
    spec: dict[str, Any],
    selected_option_ids: list[str] | None,
    displayed_options: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    ids = selected_option_ids or []
    if len(ids) != len(set(ids)):
        raise HTTPException(status_code=400, detail="duplicate selected options")
    if displayed_options:
        displayed_by_id = {
            str(option.get("option_id")): option
            for option in displayed_options
            if isinstance(option, dict) and option.get("option_id")
        }
        spec_by_body = {str(option["body"]): option for option in spec["options"]}
        spec_by_id = {str(option["option_id"]): option for option in spec["options"]}
        selected_displays = [displayed_by_id.get(str(option_id)) for option_id in ids]
        if any(option is None for option in selected_displays):
            raise HTTPException(status_code=400, detail="invalid selected options")
        options = [spec_by_id.get(str(option["option_id"])) or spec_by_body.get(str(option["body"])) for option in selected_displays]
    else:
        options = [_learning_option_meta(spec, option_id) for option_id in ids]
    if any(option is None for option in options):
        raise HTTPException(status_code=400, detail="invalid selected options")
    return options


def _selected_labels(options: list[dict[str, Any]]) -> str:
    return " / ".join(option["label"] for option in options)


def _option_misconception(option: Any) -> str | None:
    return option.misconception_type if hasattr(option, "misconception_type") else option.get("misconception_type")


def _validate_multi_select_options(options: list[Any], selected_count: int) -> None:
    unknown_count = sum(_option_misconception(option) == "unknown" for option in options)
    if unknown_count == 1 and selected_count == 1:
        return
    if unknown_count:
        raise HTTPException(status_code=400, detail="unknown option cannot be combined with other options")
    if selected_count != 3 or len(options) != selected_count:
        raise HTTPException(status_code=400, detail="select exactly three options or only the unknown option")


def _option_is_correct(option: Any) -> bool:
    return bool(option.is_correct if hasattr(option, "is_correct") else option.get("is_correct"))


def _classify_selected_options(
    options: list[Any],
) -> tuple[bool, str | None, str]:
    misconceptions = [_option_misconception(option) for option in options]
    if "M3" in misconceptions:
        return False, "M3", "misconception"
    if "M1" in misconceptions:
        return False, "M1", "misconception"
    options_are_correct = len(options) in {1, 3} and all(_option_is_correct(option) for option in options)
    if options_are_correct:
        return True, None, "stable_correct"
    return False, "unknown", "unknown"


def _fixed_feedback_for_options(options: list[dict[str, Any]], spec: dict[str, Any]) -> dict[str, Any]:
    if not options:
        is_correct, mtype, status = False, "unknown", "unknown"
        selected_label_text = "未選択"
    else:
        is_correct, mtype, status = _classify_selected_options(options)
        selected_label_text = _selected_labels(options)
    if spec.get("selection_mode") == "grouped_single":
        is_correct = all(_option_is_correct(option) for option in options)
        mtype = None if is_correct else primary_type([_option_misconception(option) for option in options])
        status = "stable_correct" if is_correct else ("unknown" if mtype == "unknown" else "misconception")
    return {
        "feedback": "選択内容は十分です。次の確認へ進みます。" if is_correct else "選択内容はまだ不十分です。教材を確認して、もう一度選び直してください。",
        "is_sufficient": is_correct,
        "next_action": "move_next" if is_correct else "continue",
        "learning_misconception_type": mtype,
        "learning_misconception_confidence": 0.95,
        "learning_misconception_reason": ("設問ごとの単一選択で判定しました。" if spec.get("selection_mode") == "grouped_single" else "固定3選択式問題で正解選択肢だけを選びました。" if is_correct else f"固定3選択式問題で{mtype}相当として判定しました。"),
        "state_update_reason": "fixed_multi_select_correct" if is_correct else f"fixed_multi_select_{status}",
        "selected_option_body": selected_label_text,
    }


def _practice_question_text(practice_question: dict[str, Any] | None) -> str:
    if not practice_question:
        return ""
    if practice_question.get("body"):
        return practice_question["body"]
    return ""


def _misconception_teaching_guidance(misconception_type: str | None) -> str:
    return {
        "M1": "単一の誤った命題、正しい考え、反例、誤りの理由を教材のセクション本文へ含める。専用見出しや記述順序は要求しない。",
        "M3": "対象概念の誤カテゴリー、正カテゴリー、境界基準、近いカテゴリーとの比較を教材のセクション本文へ含める。専用見出しや記述順序は要求しない。",
        "unknown": "誤概念を推測せず、対象用語の意味や仕組みと、別事例への適用確認を教材本文に含める。",
    }.get(misconception_type, "現在の構成用語の定義、役割、判断基準を短く整理する。")


async def _generate_validated_tutoring_turn(
    db: Session,
    payload: dict[str, Any],
    *,
    forbidden_strings: list[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    group = payload.get("group_condition", "proposed")
    expected_type = expected_mandatory_type({**payload, "group_condition": group}) if group == "proposed" else None
    selected_strategy = strategy_for(expected_type, None, group)
    term_label = (payload.get("term") or {}).get("label")
    retry_limit = MANDATORY_ELEMENT_MAX_ATTEMPTS
    request_payload = {**payload, "generation_attempt": 1}
    validation: dict[str, Any] = {}
    first_displayable: tuple[dict[str, Any], dict[str, Any], int] | None = None
    for attempt in range(1, retry_limit + 1):
        try:
            result = await _ai_call(db, "generate_tutoring_turn", request_payload)
        except Exception:
            if attempt > 1 and first_displayable is not None:
                candidate, candidate_validation, candidate_attempt = first_displayable
                fallback_validation = {
                    **candidate_validation,
                    "valid": False,
                    "attempts": attempt - 1,
                    "generation_calls": attempt,
                    "fallback_used": True,
                    "fallback_reason": "retry_generation_failed",
                    "returned_attempt": candidate_attempt,
                }
                _attach_generation_validation(
                    db,
                    {**payload, "generation_attempt": candidate_attempt},
                    fallback_validation,
                )
                return candidate, fallback_validation
            raise
        mandatory = validate_mandatory_elements(result, expected_type, term_label)
        contract = validate_teaching_contract(result, expected_type, payload, term_label)
        safety = validate_tutoring_material_safety(result, forbidden_strings)
        length_metrics = tutoring_material_length_metrics(result)
        structure = validate_material_structure(result, term_label)
        strategy_valid = result.get("teaching_strategy") == selected_strategy
        retry_missing = list(dict.fromkeys([
            *mandatory.get("missing", []), *contract.get("missing", []),
            *safety.get("missing", []), *structure["missing"],
        ]))
        if not strategy_valid:
            retry_missing.append("teaching_strategy.mismatch")
        validation = {
            **mandatory,
            "valid": mandatory["valid"] and contract["valid"] and safety["valid"] and structure["valid"] and strategy_valid,
            "missing": retry_missing,
            "teaching_contract": contract,
            "material_safety": safety,
            "material_length_metrics": length_metrics,
            "material_structure": structure,
            "teaching_strategy": {"expected": selected_strategy, "actual": result.get("teaching_strategy"), "valid": strategy_valid},
            "attempt": attempt,
        }
        _attach_generation_validation(db, request_payload, validation)
        if validation["valid"]:
            return result, {**validation, "attempts": attempt, "generation_calls": attempt}
        material = result.get("tutor_message")
        if first_displayable is None and isinstance(material, str) and material.strip():
            # Keep the backend-selected strategy authoritative on fallback.
            fallback_result = {**result, "teaching_strategy": selected_strategy}
            first_displayable = (fallback_result, validation, attempt)
        if attempt < retry_limit:
            request_payload = {**payload, "generation_attempt": attempt + 1}
            if retry_missing:
                request_payload["mandatory_element_retry"] = {"attempt": attempt + 1, "missing": retry_missing}
    if first_displayable is not None:
        candidate, candidate_validation, candidate_attempt = first_displayable
        fallback_validation = {
            **candidate_validation,
            "valid": False,
            "attempts": retry_limit,
            "generation_calls": retry_limit,
            "fallback_used": True,
            "fallback_reason": "validation_failed",
            "returned_attempt": candidate_attempt,
        }
        _attach_generation_validation(
            db,
            {**payload, "generation_attempt": candidate_attempt},
            fallback_validation,
        )
        return candidate, fallback_validation
    raise HTTPException(status_code=503, detail={
        "error_code": "teaching_contract_invalid",
        "message": "教材の生成契約を満たす教材を生成できませんでした。",
        "missing": validation.get("missing", []),
    })


def _attach_generation_validation(
    db: Session | None,
    request_payload: dict[str, Any],
    validation: dict[str, Any],
) -> None:
    """Attach server-side validation to the matching existing AI-call log."""
    if db is None:
        return

    participant_id = request_payload.get("participant_id")
    term_slug = (request_payload.get("term") or {}).get("slug")
    attempt = request_payload.get("generation_attempt", 1)
    if not participant_id or not term_slug:
        raise RuntimeError(
            "tutoring generation validation requires participant and term identifiers"
        )

    def matches(log: AICallLog) -> bool:
        logged = log.request_payload or {}
        return (
            log.purpose == "generate_tutoring_turn"
            and logged.get("participant_id") == participant_id
            and (logged.get("term") or {}).get("slug") == term_slug
            and logged.get("generation_attempt", 1) == attempt
        )

    deferred_logs = db.info.get("deferred_ai_logs", [])
    log = next((candidate for candidate in reversed(deferred_logs) if matches(candidate)), None)
    if log is None:
        candidates = (
            db.query(AICallLog)
            .filter_by(purpose="generate_tutoring_turn")
            .order_by(AICallLog.created_at.desc(), AICallLog.id.desc())
            .limit(50)
            .all()
        )
        log = next((candidate for candidate in candidates if matches(candidate)), None)
    if log is None:
        raise RuntimeError("tutoring generation validation has no matching AI-call log")

    log.response_payload = {
        **(log.response_payload or {}),
        "generation_validation": validation,
    }
    if not db.info.get("defer_commits"):
        db.commit()


def _practice_meta(turn: TutorTurn | None) -> dict[str, Any]:
    if not turn or not isinstance(turn.practice_question_json, dict):
        return {}
    return turn.practice_question_json.get("stage_meta") or {}


def _learning_stage_for_misconception(misconception_type: str | None, status: str | None = None) -> str:
    return "enrichment" if misconception_type == "unknown" or status == "unknown" else "conceptual_change"


def _learning_stage_label_for_state(state: LearnerState) -> str:
    if state.current_status in {"misconception", "unknown"}:
        return LEARNING_STAGE_LABELS[_learning_stage_for_misconception(state.primary_misconception, state.current_status)]
    return "概念理解を確認"


def _learning_position(db: Session, session: TutorSession, term: Term, participant: Participant) -> dict[str, Any]:
    state = db.query(LearnerState).filter_by(participant_id=session.participant_id, term_id=session.term_id).one_or_none()
    turns = (
        db.query(TutorTurn)
        .filter_by(tutor_session_id=session.id)
        .order_by(TutorTurn.turn_index)
        .all()
    )
    stage = _learning_stage_for_misconception(state.primary_misconception if state else None, state.current_status if state else None)
    for turn in turns:
        if not turn.learner_response:
            continue
        grading = turn.grading_json or {}
        if grading.get("is_sufficient"):
            stage = "final_feedback"
        else:
            stage = _learning_stage_for_misconception(grading.get("learning_misconception_type"), grading.get("diagnosed_status"))
    return {
        "learning_stage": stage,
        "learning_stage_label": LEARNING_STAGE_LABELS[stage],
        "component_terms": _component_terms(term.slug, term.label),
    }


def _actual_tutoring_input(payload: dict[str, Any], group_condition: str) -> dict[str, Any]:
    return project_model_payload(payload, proposed=group_condition == "proposed")


def _merge_stage_meta(practice_question: dict[str, Any], position: dict[str, Any]) -> dict[str, Any]:
    practice_question = dict(practice_question or {})
    practice_question["stage_meta"] = {
        "learning_stage": position["learning_stage"],
        "learning_stage_label": position["learning_stage_label"],
        "component_terms": position.get("component_terms") or [],
    }
    return practice_question


def session_misconception_history(db: Session, session_id: str) -> list[dict[str, Any]]:
    session = db.get(TutorSession, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="tutor session not found")
    assert_current_experiment(get_participant(db, session.participant_id))
    turns = db.query(TutorTurn).filter_by(tutor_session_id=session_id).order_by(TutorTurn.turn_index).all()
    history = []
    for turn in turns:
        grading = turn.grading_json or {}
        if "learning_misconception_type" not in grading:
            continue
        stage = grading.get("learning_stage") or "conceptual_change"
        history.append({
            "turn_id": turn.id,
            "turn_index": turn.turn_index,
            "learning_stage": stage,
            "label": LEARNING_STAGE_LABELS.get(stage, "概念変化"),
            "misconception_type": grading.get("learning_misconception_type"),
            "confidence": grading.get("learning_misconception_confidence"),
            "reason": grading.get("learning_misconception_reason"),
            "is_sufficient": grading.get("is_sufficient"),
        })
    return history


def _rag_query(*parts: str | None) -> str:
    return " ".join(part.strip() for part in parts if part and part.strip())


def _rag_context(term_slug: str, *parts: str | None) -> dict[str, Any]:
    term_config = content_term(term_slug)
    return retrieve_rag_context(
        _rag_query(*parts),
        top_k=3,
        allowed_sections=term_config.get("rag_sections") or [],
        topic_slug=term_slug,
        rag_dir=term_config.get("rag_dir"),
    )


def _pretest_teaching_targets(
    term_slug: str, options: list[QuestionOption], *, bank_version: str
) -> list[dict[str, Any]]:
    """Build proposal-only targets from selected pretest distractors and seed metadata."""
    targets: list[dict[str, Any]] = []
    for option in sorted(options, key=lambda item: item.option_label):
        if option.is_correct or option.misconception_type not in {"M1", "M3"}:
            continue
        metadata = teaching_target_for_option(term_slug, option.option_label, bank_version=bank_version)
        if not metadata:
            continue
        target = {
            "claim_id": f"{term_slug}:pretest:{option.option_label}",
            "term_slug": term_slug,
            "option_label": option.option_label,
            "observed_claim": option.body,
            "corrected_claim": metadata["corrected_claim"],
            "mechanism_explanation": metadata["mechanism_explanation"],
            "contrast_example": metadata["contrast_example"],
            "misconception_type": option.misconception_type,
            "evidence_source": "pretest_selected_option",
            "interpretation": "observed_choice_not_confirmed_belief",
        }
        for field in ("wrong_category", "correct_category", "boundary_criterion"):
            if metadata.get(field):
                target[field] = metadata[field]
        targets.append(target)
    return targets


def _primary_pretest_target(targets: list[dict[str, Any]], misconception_type: str | None) -> dict[str, Any] | None:
    """Select only an observed target for the active M1/M3 teaching strategy."""
    if misconception_type not in {"M1", "M3"}:
        return None
    return next(
        (target for target in targets if target.get("misconception_type") == misconception_type),
        None,
    )


def get_participant(db: Session, participant_id: str, *, for_update: bool = False) -> Participant:
    query = db.query(Participant).filter_by(id=participant_id)
    if for_update:
        query = query.with_for_update()
    participant = query.one_or_none()
    if not participant:
        raise HTTPException(status_code=404, detail="participant not found")
    return participant


def participant_give_up_counts(db: Session, participant_ids: list[str]) -> dict[tuple[str, str], int]:
    if not participant_ids:
        return {}
    rows = (
        db.query(AuditEvent.entity_id, AuditEvent.action, func.count(AuditEvent.id))
        .filter(
            AuditEvent.entity_type == "participant",
            AuditEvent.action.in_(["give_up_learning", "give_up_experiment"]),
            AuditEvent.entity_id.in_(participant_ids),
        )
        .group_by(AuditEvent.entity_id, AuditEvent.action)
        .all()
    )
    return {(entity_id, action): int(count) for entity_id, action, count in rows}


def _assert_participant_active(participant: Participant) -> None:
    assert_current_experiment(participant)
    if participant.current_step == "finish" or participant.completed_at is not None:
        raise HTTPException(status_code=409, detail=EXPERIMENT_FINISHED_DETAIL)


def _assert_learning_available(participant: Participant) -> None:
    _assert_participant_active(participant)
    if participant.current_step not in LEARNING_ALLOWED_STEPS:
        raise HTTPException(status_code=409, detail=LEARNING_NOT_AVAILABLE_DETAIL)


def _assert_learning_give_up_available(participant: Participant) -> None:
    _assert_participant_active(participant)
    if participant.current_step != "learning_targets":
        raise HTTPException(status_code=409, detail=LEARNING_NOT_AVAILABLE_DETAIL)


def _assert_retest_available(participant: Participant) -> None:
    _assert_participant_active(participant)
    if participant.current_step not in RETEST_ALLOWED_STEPS:
        raise HTTPException(status_code=409, detail=RETEST_NOT_AVAILABLE_DETAIL)


def _assert_phase_available(participant: Participant, phase: str) -> None:
    if phase not in ATTEMPT_PHASES:
        raise HTTPException(status_code=400, detail="unsupported attempt phase")
    if phase == "pretest":
        if participant.current_step != "pretest":
            raise HTTPException(status_code=409, detail="この参加者はテスト対象ではありません。")
    elif phase == "retest":
        _assert_retest_available(participant)
    elif phase == "final_test":
        if (
            participant_test_content_mode(participant) == FOUR_TOPIC_FUNDAMENTALS
            or participant.current_step != "final_test"
        ):
            raise HTTPException(status_code=409, detail=FINAL_TEST_NOT_AVAILABLE_DETAIL)


def _close_open_tutor_sessions(db: Session, participant_id: str) -> int:
    open_sessions = db.query(TutorSession).filter_by(participant_id=participant_id, ended_at=None).all()
    ended_at = now()
    for session in open_sessions:
        if _prefetch_state(session) in PREFETCH_WAITING_STATES | {"failed"}:
            session.prefetch_state = "discarded"
            session.prefetch_discarded_at = ended_at
            session.prefetch_error_code = "participant_session_closed"
            _update_prefetch_ai_logs(db, session.id, disposition="discarded", error_code="participant_session_closed")
        session.ended_at = ended_at
    return len(open_sessions)


def give_up_learning(db: Session, participant_id: str) -> dict[str, Any]:
    """Skip the current learning session and make the next step the retest."""
    participant = get_participant(db, participant_id, for_update=True)
    _assert_learning_give_up_available(participant)
    before_step = participant.current_step
    closed_sessions = _close_open_tutor_sessions(db, participant.id)
    participant.current_step = "retest"
    db.add(
        AuditEvent(
            actor="participant",
            action="give_up_learning",
            entity_type="participant",
            entity_id=participant.id,
            before_json={"current_step": before_step},
            after_json={"current_step": participant.current_step, "closed_tutor_sessions": closed_sessions},
        )
    )
    _commit(db)
    return {
        "status": "completed",
        "action": "give_up_learning",
        "next_step": participant.current_step,
        "next_url": _next_url(participant.current_step),
        "closed_tutor_sessions": closed_sessions,
    }


def give_up_experiment(db: Session, participant_id: str) -> dict[str, Any]:
    """End the participant's experiment and route test users to the survey."""
    participant = get_participant(db, participant_id, for_update=True)
    assert_current_experiment(participant)
    before_step = participant.current_step
    before_completed_at = participant.completed_at.isoformat() if participant.completed_at else None
    already_finished = participant.current_step == "finish" and participant.completed_at is not None

    if already_finished:
        closed_sessions = _close_open_tutor_sessions(db, participant.id)
        if closed_sessions:
            _commit(db)
        return {
            "status": "completed",
            "action": "give_up_experiment",
            "next_step": participant.current_step,
            "next_url": _next_url(participant.current_step),
            "closed_tutor_sessions": closed_sessions,
        }

    if before_step == "survey":
        if participant.completion_reason == "give_up":
            return {
                "status": "completed",
                "action": "give_up_experiment",
                "next_step": participant.current_step,
                "next_url": _next_url(participant.current_step),
                "closed_tutor_sessions": 0,
            }
        raise HTTPException(status_code=409, detail="この参加者はアンケート対象です。")

    closed_sessions = _close_open_tutor_sessions(db, participant.id)
    participant.current_step = "survey" if before_step in {"retest", "final_test"} else "finish"
    participant.completed_at = participant.completed_at or now()
    participant.completion_reason = "give_up"
    db.add(
        AuditEvent(
            actor="participant",
            action="give_up_experiment",
            entity_type="participant",
            entity_id=participant.id,
            before_json={"current_step": before_step, "completed_at": before_completed_at},
            after_json={
                "current_step": participant.current_step,
                "completed_at": participant.completed_at.isoformat(),
                "completion_reason": participant.completion_reason,
                "closed_tutor_sessions": closed_sessions,
            },
        )
    )
    _commit(db)
    return {
        "status": "completed",
        "action": "give_up_experiment",
        "next_step": participant.current_step,
        "next_url": _next_url(participant.current_step),
        "closed_tutor_sessions": closed_sessions,
    }


def next_display_code(db: Session) -> str:
    max_number = 0
    for (display_code,) in db.query(Participant.display_code).all():
        match = re.fullmatch(r"P(\d+)", display_code or "")
        if match:
            max_number = max(max_number, int(match.group(1)))
    return f"P{max_number + 1:03d}"


def create_participant(
    db: Session,
    assignment_code: str | None,
    consent_checked: bool,
    participant_code: str,
) -> Participant:
    from app.services.identity_mapping import CONSENT_DOCUMENT_VERSION, validate_participant_code
    if not consent_checked:
        raise HTTPException(status_code=400, detail="同意書への同意が必要です。")
    validate_participant_code(participant_code)
    if db.query(Participant.id).filter(
        (Participant.participant_code == participant_code) | (Participant.id == participant_code)
    ).first():
        raise HTTPException(status_code=409, detail="この参加者用コードでは登録できません。コードを確認してください。")
    normalized_code = (assignment_code or "").strip().upper()
    group_condition_by_code = {"A": "proposed", "B": "control"}
    group_condition = group_condition_by_code.get(normalized_code)
    if group_condition is None:
        raise HTTPException(status_code=400, detail="管理者から伝えられた群割当用コード（AまたはB）が必要です。")
    participant = Participant(
        id=new_id(),
        participant_code=participant_code,
        display_code=next_display_code(db),
        show_pretest_results=False,
        show_retest_results=False,
        show_question_reviews=True,
        first_question_only=True,
        learning_material_glossary_mode=INTEGRATED_MATERIAL,
        test_content_mode=FOUR_TOPIC_FUNDAMENTALS,
        group_condition=group_condition,
        assignment_method="admin_code",
        consent_checked=consent_checked,
        consent_document_version=CONSENT_DOCUMENT_VERSION,
        consented_at=now(),
        current_step="presurvey",
        learning_content_version=LEARNING_CONTENT_VERSION,
        test_page_mode="per_term",
        experiment_spec_version=CURRENT_EXPERIMENT_SPEC_VERSION,
        protocol_id=CURRENT_PROTOCOL_ID,
        option_order_mode=current_option_order_mode(db),
        retest_cycles_completed=0,
        started_at=now(),
    )
    db.add(participant)
    try:
        _commit(db)
    except IntegrityError as exc:
        db.rollback()
        duplicate_code = db.query(Participant.id).filter(
            (Participant.participant_code == participant_code) | (Participant.id == participant_code)
        ).first()
        if duplicate_code:
            raise HTTPException(status_code=409, detail="この参加者用コードでは登録できません。コードを確認してください。") from exc
        raise HTTPException(status_code=409, detail="参加登録を確定できませんでした。もう一度お試しください。") from exc
    db.refresh(participant)
    return participant


def submit_presurvey(db: Session, participant_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    participant = get_participant(db, participant_id, for_update=True)
    assert_current_experiment(participant)
    try:
        responses = validate_presurvey_payload(payload, participant.test_content_mode)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="事前アンケートの内容が現在の参加者設定と一致しません。") from exc
    survey_version = responses["survey_version"]
    existing = (
        db.query(ParticipantSurvey)
        .filter_by(participant_id=participant.id, phase="presurvey")
        .order_by(ParticipantSurvey.created_at.desc(), ParticipantSurvey.id.desc())
        .first()
    )
    if existing is not None:
        if existing.survey_version != survey_version or existing.responses_json != {
            key: value for key, value in responses.items() if key != "survey_version"
        }:
            raise HTTPException(status_code=409, detail="事前アンケートはすでに保存されており、変更できません。")
        return {
            "status": "completed",
            "survey_id": existing.id,
            "next_step": participant.current_step,
            "next_url": _next_url(participant.current_step),
        }
    if participant.current_step != "presurvey":
        raise HTTPException(status_code=409, detail="この参加者は事前アンケート対象ではありません。")

    before_step = participant.current_step
    existing = ParticipantSurvey(
        participant_id=participant.id,
        phase="presurvey",
        survey_version=survey_version,
        responses_json={key: value for key, value in responses.items() if key != "survey_version"},
    )
    db.add(existing)
    db.flush()
    participant.current_step = "pretest"
    db.add(AuditEvent(
        actor="participant",
        action="submit_presurvey",
        entity_type="participant",
        entity_id=participant.id,
        before_json={"current_step": before_step},
        after_json={"current_step": participant.current_step, "survey_id": existing.id},
    ))
    _commit(db)
    db.refresh(existing)
    return {
        "status": "completed",
        "survey_id": existing.id,
        "next_step": participant.current_step,
        "next_url": _next_url(participant.current_step),
    }


def submit_survey(db: Session, participant_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Save the versioned questionnaire without reusing legacy five-point values."""
    participant = get_participant(db, participant_id, for_update=True)
    assert_current_experiment(participant)
    discard_unconsumed_prefetches(db, participant.id, reason="experiment_finished")
    existing = (
        db.query(ParticipantSurvey)
        .filter_by(participant_id=participant.id, phase="posttest")
        .order_by(ParticipantSurvey.created_at.desc(), ParticipantSurvey.id.desc())
        .first()
    )
    if participant.current_step == "finish":
        if participant.completion_reason in {"completed", "give_up"} and existing:
            return {
                "status": "completed",
                "survey_id": existing.id,
                "next_step": "finish",
                "next_url": _next_url("finish"),
            }
        raise HTTPException(status_code=409, detail=EXPERIMENT_FINISHED_DETAIL)
    if participant.current_step != "survey":
        raise HTTPException(status_code=409, detail="この参加者はアンケート対象ではありません。")

    before_step = participant.current_step
    if existing is None:
        responses = validate_survey_for_participant(db, participant, payload)
        existing = ParticipantSurvey(
            participant_id=participant.id,
            phase="posttest",
            survey_version=SURVEY_VERSION,
            responses_json={k: v for k, v in responses.items() if k != "free_comment"},
            free_comment=responses["free_comment"],
        )
        db.add(existing)
        db.flush()

    participant.current_step = "finish"
    participant.completed_at = participant.completed_at or now()
    if participant.completion_reason != "give_up":
        participant.completion_reason = "completed"
    db.add(
        AuditEvent(
            actor="participant",
            action="submit_survey",
            entity_type="participant",
            entity_id=participant.id,
            before_json={"current_step": before_step},
            after_json={
                "current_step": participant.current_step,
                "completion_reason": participant.completion_reason,
                "survey_id": existing.id,
            },
        )
    )
    _commit(db)
    db.refresh(existing)
    return {
        "status": "completed",
        "survey_id": existing.id,
        "next_step": participant.current_step,
        "next_url": _next_url(participant.current_step),
    }


def delete_participant(db: Session, participant_id: str) -> dict[str, Any]:
    participant = get_participant(db, participant_id, for_update=True)
    assert_current_experiment(participant)
    session_ids = [session.id for session in db.query(TutorSession).filter_by(participant_id=participant.id).all()]
    registration_keys = [row.idempotency_key for row in db.query(IdempotencyRecord).filter_by(
        participant_id=participant.id, scope="participant:create").all()]
    deleted_counts: dict[str, int] = {}

    def delete_by_participant(model: Any) -> None:
        deleted_counts[model.__tablename__] = db.query(model).filter_by(participant_id=participant.id).delete(synchronize_session=False)

    try:
        delete_by_participant(ParticipantSurvey)
        deleted_counts[ParticipantSession.__tablename__] = db.query(ParticipantSession).filter_by(participant_id=participant.id).delete(synchronize_session=False)
        delete_by_participant(TermAssignment)
        delete_by_participant(QuestionDisplayOrder)
        delete_by_participant(RecurrenceEvent)
        if session_ids:
            deleted_counts["tutor_turns"] = db.query(TutorTurn).filter(TutorTurn.tutor_session_id.in_(session_ids)).delete(synchronize_session=False)
        else:
            deleted_counts["tutor_turns"] = 0
        delete_by_participant(TutorSession)
        delete_by_participant(LearnerState)
        delete_by_participant(EvaluationSummary)
        delete_by_participant(Attempt)
        delete_by_participant(IdempotencyRecord)

        ai_logs = db.query(AICallLog).all()
        participant_ai_logs = [log for log in ai_logs if (log.request_payload or {}).get("participant_id") == participant.id]
        for log in participant_ai_logs:
            db.delete(log)
        deleted_counts["ai_call_logs"] = len(participant_ai_logs)

        audit = AuditEvent(
            actor="admin_ui",
            action="delete_participant",
            entity_type="participant",
            entity_id=participant.id,
            before_json={
                "display_code": participant.display_code,
            "experiment_spec_version": participant.experiment_spec_version,
            "can_resume": can_resume(participant),
                "group_condition": participant.group_condition,
                "current_step": participant.current_step,
                "deleted_counts": deleted_counts,
                "registration_keys": registration_keys,
                "completion_reason": participant.completion_reason,
            },
            after_json={"deleted": True, "identity_mapping_cleanup": "pending"},
        )
        db.add(audit)
        db.delete(participant)
        _commit(db)
    except Exception:
        db.rollback()
        raise

    return {"participant_id": participant.id, "deleted": True, "deleted_counts": deleted_counts}


def _source_question_phase(phase: str) -> str:
    return phase


def _retest_variant_number(question: Question) -> int:
    match = re.fullmatch(r"retest_v(\d+)(?:_q[12])?", question.variant_key or "")
    return int(match.group(1)) if match else 1


def post_pretest_tests_completed(db: Session, participant: Participant) -> int:
    # final_test is the first post-pretest measurement, not a learning cycle.
    scored_final = db.query(Attempt.id).filter(
        Attempt.participant_id == participant.id,
        Attempt.phase == "final_test",
        Attempt.is_correct.is_not(None),
    ).first() is not None
    return (participant.retest_cycles_completed or 0) + int(scored_final)


def post_pretest_test_progress(db: Session, participant: Participant) -> dict[str, int | None]:
    return {
        "post_pretest_tests_completed": post_pretest_tests_completed(db, participant) if can_resume(participant) else None,
        "post_pretest_test_limit": MAX_POST_PRETEST_TESTS if can_resume(participant) else None,
    }


def experiment_progress(db: Session, participant: Participant) -> dict[str, str | int] | None:
    if not can_resume(participant):
        return None

    if participant.current_step == "presurvey":
        return {"stage_id": "presurvey", "label": "事前アンケート", "percent": 0}
    if participant.current_step == "pretest":
        return {"stage_id": "pretest", "label": "事前テスト・採点中", "percent": 0}
    if participant.current_step in {"learning_targets", "retest", "final_test"}:
        completed = post_pretest_tests_completed(db, participant)
        if participant.current_step == "final_test" and completed != 0:
            return None
        if completed == 0:
            return {
                "stage_id": "post_pretest_1",
                "label": "再テスト1までの学習・再テスト1",
                "percent": 25,
            }
        if completed == 1:
            return {
                "stage_id": "post_pretest_2",
                "label": "再テスト2までの学習・再テスト2",
                "percent": 50,
            }
        return None
    if participant.current_step == "survey":
        return {"stage_id": "survey", "label": "アンケート", "percent": 75}
    if participant.current_step == "finish":
        return {"stage_id": "complete", "label": "実験手続き完了", "percent": 100}
    return None


def _expected_test_variant(db: Session, participant: Participant, phase: str) -> str:
    if phase == "pretest":
        return "pretest_v1"
    completed = post_pretest_tests_completed(db, participant)
    if completed >= MAX_POST_PRETEST_TESTS or (phase == "final_test" and completed != 0):
        raise HTTPException(status_code=409, detail="事前テスト後のテスト回数上限に達しています。")
    return f"retest_v{completed + 1}"


def _test_round_key_for_question(db: Session, participant: Participant, phase: str, question: Question) -> str | None:
    if phase == "pretest":
        return "test"
    if phase == "final_test":
        return "retest_1"
    if phase == "retest":
        return f"retest_{_retest_variant_number(question)}"
    return None


def _test_round_display_label(test_round: str | None) -> str | None:
    if test_round == "test":
        return "テスト"
    match = re.fullmatch(r"retest_(\d+)", test_round or "")
    if match:
        return f"再テスト{match.group(1)}"
    return None


def _question_query_for_phase(db: Session, participant: Participant, phase: str):
    source_phase = "retest" if uses_split(participant) and phase == "final_test" else _source_question_phase(phase)
    term_slugs = _test_term_slugs(participant)
    query = db.query(Question).join(Term, Question.term_id == Term.id).filter(Question.phase == source_phase, Question.is_active.is_(True), Term.is_active.is_(True))
    query = query.filter(Question.construct_key.in_([
        assessment_construct_key(slug, phase, bank_version=assessment_bank_for_participant(participant))
        for slug in term_slugs
    ]))
    if phase == "pretest":
        query = query.filter(Term.slug.in_(term_slugs))
    if phase == "retest":
        query = query.filter(Term.slug.in_(term_slugs))
    return query.order_by(Term.display_order, Question.variant_key)


def _question_for_phase_variant(
    db: Session,
    participant: Participant,
    term_id: str,
    phase: str,
    candidates: list[Question],
) -> Question | None:
    if not candidates:
        return None
    expected_key = _expected_test_variant(db, participant, phase)
    selected = next((question for question in candidates if question.variant_key == expected_key), None)
    if selected is None:
        raise HTTPException(status_code=503, detail="今回のテスト問題が見つかりません。管理者に連絡してください。")
    return selected


def _displayed_options(db: Session, participant: Participant, question: Question) -> list[dict[str, Any]]:
    options = db.query(QuestionOption).filter(QuestionOption.question_id == question.id, QuestionOption.option_label.in_(list("ABCDEFGHIJ"))).order_by(QuestionOption.default_order).all()
    term = db.get(Term, question.term_id)
    if term is None:
        raise HTTPException(status_code=404, detail="question term not found")
    try:
        item_index = assessment_bank_index(term.slug, question.phase, question.variant_key)
    except (ValueError, IndexError):
        item_index = 0
    return present_options(
        options,
        mode=participant.option_order_mode,
        bank="assessment",
        item_index=item_index,
    )


def _test_glossary(term_label: str, body: str, options: list[dict[str, Any]]) -> dict[str, Any]:
    return glossary_snapshot("\n\n".join([term_label, body, *(option["body"] for option in options)]))


def question_payloads(db: Session, participant_id: str, phase: str) -> list[dict[str, Any]]:
    participant = get_participant(db, participant_id)
    _assert_participant_active(participant)
    _assert_phase_available(participant, phase)
    all_questions = _question_query_for_phase(db, participant, phase).all()
    term_slugs = _test_term_slugs(participant)
    term_order = _test_term_order(participant)
    if {db.get(Term, question.term_id).slug for question in all_questions} != term_slugs:
        raise HTTPException(status_code=503, detail="今回のテスト問題が不足しています。管理者に連絡してください。")
    by_term: dict[str, list[Question]] = {}
    for question in all_questions:
        by_term.setdefault(question.term_id, []).append(question)
    questions = [q for q in all_questions if q.variant_key in {f"{_expected_test_variant(db, participant, phase)}_q{number}" for number in question_numbers(participant)}] if uses_split(participant) else [
        selected
        for term_id, candidates in by_term.items()
        if (selected := _question_for_phase_variant(db, participant, term_id, phase, candidates)) is not None
    ]
    questions = sorted(
        questions,
        key=lambda question: (term_order.get(db.get(Term, question.term_id).slug, 99), question.variant_key),
    )
    if uses_split(participant) and (len(questions) != len(term_slugs) * len(question_numbers(participant)) or any(len([q for q in questions if q.term_id == term_id]) != len(question_numbers(participant)) for term_id in by_term)):
        raise HTTPException(status_code=503, detail="今回のテスト設問が不足しています。管理者に連絡してください。")
    submitted_attempts_by_question: dict[str, Attempt] = {}
    submitted_attempts = (
        db.query(Attempt)
        .filter(
            Attempt.participant_id == participant.id,
            Attempt.phase == phase,
            Attempt.is_correct.is_(None),
        )
        .order_by(Attempt.created_at.asc(), Attempt.id.asc())
        .all()
    )
    for attempt in submitted_attempts:
        submitted_attempts_by_question.setdefault(attempt.question_id, attempt)
    out = []
    for question in questions:
        term = db.get(Term, question.term_id)
        public_options = _displayed_options(db, participant, question)
        test_round = _test_round_key_for_question(db, participant, phase, question)
        submitted_attempt = submitted_attempts_by_question.get(question.id)
        body = _variant_body_for_round(db, participant.id, question, phase)
        glossary = (
            submitted_attempt.glossary_snapshot
            if submitted_attempt
            else _test_glossary(term.label, body, public_options)
        )
        submitted_option_ids = [
            str(option_id)
            for option_id in (submitted_attempt.selected_option_ids or [])
            if option_id
        ] if submitted_attempt else []
        out.append(
            {
                "question_id": question.id,
                "term_slug": term.slug,
                "term_label": term.label,
                "body": body,
                "question_type": question.question_type,
                "options": public_options,
                "glossary": public_glossary(glossary),
                "test_round": test_round,
                "test_round_label": _test_round_display_label(test_round),
                "answer_status": "submitted" if submitted_attempt else "unanswered",
                "submitted_answer": (
                    {
                        "selected_option_ids": submitted_option_ids,
                    }
                    if submitted_attempt
                    else None
                ),
                **_selection_constraints(question.question_type, len(public_options)),
            }
        )
    return out


def pending_question_review(
    db: Session,
    participant_id: str,
    phase: str,
    questions: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    participant = get_participant(db, participant_id)
    if not uses_split(participant) or participant.show_question_reviews is not True:
        return None
    question_rows = questions if questions is not None else question_payloads(db, participant_id, phase)
    attempts_by_question = {
        attempt.question_id: attempt
        for attempt in db.query(Attempt)
        .filter(Attempt.participant_id == participant.id, Attempt.phase == phase)
        .order_by(Attempt.created_at.asc(), Attempt.id.asc())
        .all()
    }
    question_ids = {row["question_id"] for row in question_rows}
    questions_by_id = {
        question.id: question
        for question in db.query(Question).filter(Question.id.in_(question_ids)).all()
    }
    acknowledged_term_slugs: set[str] = set()
    for row in question_rows:
        question = questions_by_id.get(row["question_id"])
        if question is None:
            continue
        match = re.search(r"_q([12])$", question.variant_key or "")
        if match is None or int(match.group(1)) != question_numbers(participant)[-1]:
            continue
        attempt = attempts_by_question.get(question.id)
        if attempt is not None and attempt.question_review_acknowledged_at is not None:
            acknowledged_term_slugs.add(row["term_slug"])

    grouped: dict[str, dict[int, dict[str, Any]]] = {}
    for row in question_rows:
        if row["term_slug"] in acknowledged_term_slugs:
            continue
        question = questions_by_id.get(row["question_id"])
        if question is None:
            continue
        match = re.search(r"_q([12])$", question.variant_key or "")
        if match is None:
            continue
        number = int(match.group(1))
        attempt = attempts_by_question.get(question.id)
        if attempt is None or not attempt.selected_option_ids:
            continue
        selected_id = str(attempt.selected_option_ids[0])
        snapshot_options = attempt.option_order_snapshot or []
        selected_option = next(
            (option for option in snapshot_options if str(option.get("option_id")) == selected_id),
            None,
        )
        if selected_option is None:
            raise HTTPException(
                status_code=503,
                detail={"error_code": "question_review_snapshot_unavailable", "message": "回答表示の保存情報が見つかりません。管理者に連絡してください。"},
            )
        selected_options = _selected_options(db, attempt)
        selected_snapshot_options = [
            next(
                (option for option in snapshot_options if str(option.get("option_id")) == str(option_id)),
                None,
            )
            for option_id in attempt.selected_option_ids
        ]
        if any(option is None for option in selected_snapshot_options):
            raise HTTPException(
                status_code=503,
                detail={"error_code": "question_review_snapshot_unavailable", "message": "回答表示の保存情報が見つかりません。管理者に連絡してください。"},
            )
        result = {
            "question_number": number,
            "selected_option": {
                "label": selected_option["label"],
                "body": selected_option["body"],
            },
            "is_correct": _classify_selected_options(selected_options)[0],
        }
        if participant_test_content_mode(participant) == "four_topic_fundamentals":
            selected_correctness = {
                str(option.id): bool(option.is_correct)
                for option in selected_options
            }
            if any(
                str(option["option_id"]) not in selected_correctness
                for option in selected_snapshot_options
            ):
                raise HTTPException(
                    status_code=503,
                    detail={"error_code": "question_review_snapshot_unavailable", "message": "回答表示の保存情報が見つかりません。管理者に連絡してください。"},
                )
            result["selected_options"] = [
                {
                    "option_id": str(option["option_id"]),
                    "label": option["label"],
                    "body": option["body"],
                    "is_correct": selected_correctness[str(option["option_id"])],
                }
                for option in selected_snapshot_options
            ]
        grouped.setdefault(row["term_slug"], {})[number] = result
    for row in question_rows:
        term_slug = row["term_slug"]
        pair = grouped.get(term_slug, {})
        if set(pair) == set(question_numbers(participant)):
            return {
                "phase": phase,
                "term_slug": term_slug,
                "term_label": row["term_label"],
                "results": [pair[number] for number in question_numbers(participant)],
            }
    return None

def acknowledge_question_review(
    db: Session,
    participant_id: str,
    phase: str,
    term_slug: str,
) -> dict[str, Any]:
    participant = get_participant(db, participant_id, for_update=True)
    if phase not in TEST_PHASES:
        raise HTTPException(status_code=400, detail="unsupported test phase")
    if not uses_split(participant) or participant.show_question_reviews is not True:
        raise HTTPException(status_code=409, detail="この参加者は設問ごとの答え合わせ対象ではありません。")

    # A retry after the phase transition remains idempotent. While the phase is
    # active, the current question bank identifies the exact round to acknowledge.
    try:
        question_rows = question_payloads(db, participant.id, phase)
    except HTTPException:
        acknowledged = (
            db.query(Attempt)
            .join(Term, Attempt.term_id == Term.id)
            .join(Question, Attempt.question_id == Question.id)
            .filter(
                Attempt.participant_id == participant.id,
                Attempt.phase == phase,
                Term.slug == term_slug,
                Question.variant_key.like(f"%_q{question_numbers(participant)[-1]}"),
                Attempt.question_review_acknowledged_at.is_not(None),
            )
            .order_by(Attempt.created_at.desc(), Attempt.id.desc())
            .first()
        )
        if acknowledged is not None:
            return {
                "acknowledged": True,
                "phase": phase,
                "term_slug": term_slug,
                "current_step": participant.current_step,
                "pending_question_review": None,
                "next_question_id": None,
                "phase_complete": True,
            }
        raise

    term_rows = [row for row in question_rows if row["term_slug"] == term_slug]
    pair_attempts: dict[int, Attempt] = {}
    for row in term_rows:
        question = db.get(Question, row["question_id"])
        match = re.search(r"_q([12])$", (question.variant_key or "") if question else "")
        if match is None:
            continue
        pair_attempts[int(match.group(1))] = (
            db.query(Attempt)
            .filter_by(participant_id=participant.id, phase=phase, question_id=row["question_id"])
            .order_by(Attempt.created_at.desc(), Attempt.id.desc())
            .first()
        )
    if set(pair_attempts) != set(question_numbers(participant)) or any(attempt is None for attempt in pair_attempts.values()):
        raise HTTPException(status_code=409, detail="この用語の回答がそろっていないため、答え合わせを確認できません。")

    second_attempt = pair_attempts[question_numbers(participant)[-1]]
    if second_attempt.question_review_acknowledged_at is None:
        if any(not attempt.selected_option_ids for attempt in pair_attempts.values()):
            raise HTTPException(status_code=409, detail="この用語の回答がそろっていないため、答え合わせを確認できません。")
        current_review = pending_question_review(db, participant.id, phase, question_rows)
        if current_review is None or current_review["term_slug"] != term_slug:
            raise HTTPException(status_code=409, detail="現在の答え合わせではありません。画面を再読み込みしてください。")
        second_attempt.question_review_acknowledged_at = now()
        _commit(db)
    next_review = pending_question_review(db, participant.id, phase, question_rows)
    next_question = next(
        (row["question_id"] for row in question_rows if row.get("answer_status") != "submitted"),
        None,
    )
    return {
        "acknowledged": True,
        "phase": phase,
        "term_slug": term_slug,
        "current_step": participant.current_step,
        "pending_question_review": next_review,
        "next_question_id": next_question,
        "phase_complete": next_review is None and next_question is None,
    }
def effective_test_page_mode(participant: Participant) -> str:
    """Treat nullable historical display modes as the original per-question UI."""
    return "per_term" if participant.test_page_mode == "per_term" and uses_split(participant) else "per_question"


def _variant_body_for_round(db: Session, participant_id: str, question: Question, phase: str) -> str:
    return question.body


def _naive_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _selected_ids_from_payload(payload: dict[str, Any]) -> list[str]:
    selected_option_ids = payload.get("selected_option_ids") or []
    return [str(option_id) for option_id in selected_option_ids if option_id]


def _attempt_answer_matches_payload(attempt: Attempt, payload: dict[str, Any]) -> bool:
    stored_ids = [str(option_id) for option_id in (attempt.selected_option_ids or []) if option_id]
    return (
        attempt.question_id == payload.get("question_id")
        and attempt.phase == (payload.get("phase") or attempt.phase)
        and stored_ids == _selected_ids_from_payload(payload)
    )


def submit_attempt(db: Session, payload: dict[str, Any], idempotency_key: str | None = None) -> Attempt:
    normalized_idempotency_key = (idempotency_key or "").strip() or None
    question = db.get(Question, payload["question_id"])
    if not question:
        raise HTTPException(status_code=404, detail="question not found")
    participant = (
        db.query(Participant)
        .filter_by(id=payload["participant_id"])
        .with_for_update()
        .one_or_none()
    )
    if not participant:
        raise HTTPException(status_code=404, detail="participant not found")
    phase = payload.get("phase") or question.phase
    _assert_participant_active(participant)
    if phase not in ATTEMPT_PHASES:
        raise HTTPException(status_code=400, detail="unsupported attempt phase")
    if question.phase != phase and not (uses_split(participant) and phase == "final_test" and question.phase == "retest"):
        raise HTTPException(status_code=400, detail="question phase does not match attempt phase")
    term = db.get(Term, question.term_id)
    if not question.is_active or not term or not term.is_active:
        raise HTTPException(status_code=404, detail="question not found")
    if question.construct_key != assessment_construct_key(
        term.slug, phase, bank_version=assessment_bank_for_participant(participant)
    ):
        raise HTTPException(status_code=409, detail="この問題は現在のテスト問題と一致しません。")
    if phase in TEST_PHASES and term.slug not in _test_term_slugs(participant):
        raise HTTPException(status_code=400, detail="question is outside the active experiment terms")
    if normalized_idempotency_key:
        existing = (
            db.query(Attempt)
            .filter_by(participant_id=participant.id, idempotency_key=normalized_idempotency_key)
            .order_by(Attempt.created_at.asc(), Attempt.id.asc())
            .first()
        )
        if existing:
            if _attempt_answer_matches_payload(existing, payload):
                return existing
            raise idempotency_error(
                "idempotency_key_conflict",
                "同じIdempotency-Keyで別の回答が送信されました。元の回答を維持します。",
                attempt_id=existing.id,
            )
    _assert_phase_available(participant, phase)
    expected_key = _expected_test_variant(db, participant, phase)
    if question.variant_key not in ({f"{expected_key}_q{number}" for number in question_numbers(participant)} if uses_split(participant) else {expected_key}):
        raise HTTPException(status_code=409, detail="この問題は今回のテスト対象ではありません。")
    pending = (
        db.query(Attempt)
        .filter(
            Attempt.participant_id == participant.id,
            Attempt.question_id == question.id,
            Attempt.phase == phase,
            Attempt.is_correct.is_(None),
        )
        .order_by(Attempt.created_at.asc(), Attempt.id.asc())
        .first()
    )
    if pending:
        raise idempotency_error(
            "answer_already_submitted",
            "この問題はすでに回答済みです。回答は変更できません。",
            attempt_id=pending.id,
        )
    selected_option_ids = payload.get("selected_option_ids") or []
    selected_option_ids = [option_id for option_id in selected_option_ids if option_id]
    if len(selected_option_ids) != len(set(selected_option_ids)):
        raise HTTPException(status_code=400, detail="duplicate selected options")
    constraints = _selection_constraints(question.question_type, db.query(func.count(QuestionOption.id)).filter_by(question_id=question.id).scalar() or 0)
    selected_for_validation = db.query(QuestionOption).filter(QuestionOption.question_id == question.id, QuestionOption.id.in_(selected_option_ids or ["__none__"])).all()
    if len(selected_for_validation) != len(selected_option_ids):
        raise HTTPException(status_code=400, detail="invalid selected options")
    if constraints["selection_mode"] == "multiple":
        _validate_multi_select_options(selected_for_validation, len(selected_option_ids))
    elif len(selected_option_ids) != 1:
        raise HTTPException(status_code=400, detail="選択肢を1つ選んでください。")
    attempt_index = (
        db.query(func.count(Attempt.id))
        .filter_by(participant_id=participant.id, question_id=question.id, phase=phase)
        .scalar()
        or 0
    ) + 1
    body = _variant_body_for_round(db, participant.id, question, phase)
    public_options = _displayed_options(db, participant, question)
    attempt = Attempt(
        participant_id=participant.id,
        term_id=question.term_id,
        question_id=question.id,
        phase=phase,
        test_round=_test_round_key_for_question(db, participant, phase, question),
        attempt_index=attempt_index,
        selected_option_ids=selected_option_ids or None,
        response_time_sec=payload.get("response_time_sec"),
        question_shown_at=_naive_datetime(payload.get("question_shown_at")),
        answered_at=_naive_datetime(payload.get("answered_at")),
        question_body_snapshot=body,
        option_order_snapshot=public_options,
        glossary_snapshot=_test_glossary(term.label, body, public_options),
        test_page_timing_json=payload.get("test_page_timing_json"),
        idempotency_key=normalized_idempotency_key,
    )
    db.add(attempt)
    _commit(db)
    db.refresh(attempt)
    return attempt


def submit_test_term_page(db: Session, payload: dict[str, Any]) -> list[Attempt]:
    """Persist a term page atomically, respecting an outer idempotent transaction."""
    previous_defer_commits = db.info.get("defer_commits", False)
    db.info["defer_commits"] = True
    try:
        attempts = _submit_test_term_page_in_transaction(db, payload)
        if not previous_defer_commits:
            db.commit()
        return attempts
    except Exception:
        if not previous_defer_commits:
            db.rollback()
        raise
    finally:
        if previous_defer_commits:
            db.info["defer_commits"] = previous_defer_commits
        else:
            db.info.pop("defer_commits", None)


def _submit_test_term_page_in_transaction(db: Session, payload: dict[str, Any]) -> list[Attempt]:
    participant = (
        db.query(Participant)
        .filter_by(id=payload["participant_id"])
        .with_for_update()
        .one_or_none()
    )
    if participant is None:
        raise HTTPException(status_code=404, detail="participant not found")
    if effective_test_page_mode(participant) != "per_term":
        raise HTTPException(status_code=409, detail="この参加者は用語ページ形式のテスト対象ではありません。")
    phase = payload["phase"]
    _assert_participant_active(participant)
    _assert_phase_available(participant, phase)

    questions_by_id = {question["question_id"]: question for question in question_payloads(db, participant.id, phase)}
    answers = payload.get("answers") or []
    page_count = len(question_numbers(participant))
    if len(answers) != page_count:
        raise HTTPException(status_code=400, detail=f"1ページにつき{page_count}設問への回答が必要です。")
    answer_ids = [str(answer.get("question_id") or "") for answer in answers]
    if len(set(answer_ids)) != page_count or any(question_id not in questions_by_id for question_id in answer_ids):
        raise HTTPException(status_code=409, detail="この設問は今回の用語ページと一致しません。")
    selected_questions = [questions_by_id[question_id] for question_id in answer_ids]
    if any(question["term_slug"] != payload["term_slug"] for question in selected_questions):
        raise HTTPException(status_code=409, detail="同じ用語の設問を指定してください。")
    if any(question["test_round"] != payload["test_round"] for question in selected_questions):
        raise HTTPException(status_code=409, detail="この用語ページのテスト回次が一致しません。")
    variants = {
        db.get(Question, question_id).variant_key
        for question_id in answer_ids
    }
    expected_variant = _expected_test_variant(db, participant, phase)
    if variants != {f"{expected_variant}_q{number}" for number in question_numbers(participant)}:
        raise HTTPException(status_code=409, detail="今回の用語ページの設問がそろっていません。")
    if not math.isfinite(float(payload["elapsed_time_sec"])) or payload["elapsed_time_sec"] <= 0:
        raise HTTPException(status_code=400, detail="ページ回答時間は0秒より大きい必要があります。")

    page_timing = {
        "page_id": str(payload["page_id"]),
        "measurement_version": "term_page_v1",
        "elapsed_time_sec": float(payload["elapsed_time_sec"]),
    }
    attempts: list[Attempt] = []
    for answer in answers:
        question_id = str(answer["question_id"])
        selected_option_ids = [str(option_id) for option_id in (answer.get("selected_option_ids") or []) if option_id]
        if len(selected_option_ids) != len(set(selected_option_ids)):
            raise HTTPException(status_code=400, detail="選択肢を重複して指定できません。")
        question_row = questions_by_id[question_id]
        question = db.get(Question, question_id)
        constraints = _selection_constraints(question.question_type, len(question_row["options"]))
        selected_rows = db.query(QuestionOption).filter(
            QuestionOption.question_id == question_id,
            QuestionOption.id.in_(selected_option_ids or ["__none__"]),
        ).all()
        if len(selected_rows) != len(selected_option_ids):
            raise HTTPException(status_code=400, detail="invalid selected options")
        if constraints["selection_mode"] == "multiple":
            _validate_multi_select_options(selected_rows, len(selected_option_ids))
        elif len(selected_option_ids) != 1:
            raise HTTPException(status_code=400, detail="各設問で選択肢を1つ選んでください。")

        existing = (
            db.query(Attempt)
            .filter_by(participant_id=participant.id, question_id=question_id, phase=phase, is_correct=None)
            .order_by(Attempt.created_at.asc(), Attempt.id.asc())
            .first()
        )
        if existing:
            existing_ids = [str(option_id) for option_id in (existing.selected_option_ids or []) if option_id]
            if existing_ids != selected_option_ids:
                raise idempotency_error(
                    "answer_already_submitted",
                    "この問題はすでに別の回答で保存されています。保存済み回答を維持します。",
                    attempt_id=existing.id,
                )
            attempts.append(existing)
            continue

        attempt = submit_attempt(
            db,
            {
                "participant_id": participant.id,
                "question_id": question_id,
                "phase": phase,
                "selected_option_ids": selected_option_ids,
                "response_time_sec": None,
                "question_shown_at": payload["question_shown_at"],
                "answered_at": payload["answered_at"],
                "test_page_timing_json": page_timing,
            },
        )
        attempts.append(attempt)
    if len(attempts) != page_count:
        raise HTTPException(status_code=500, detail="用語ページの回答保存を完了できませんでした。")
    for attempt in attempts:
        attempt.response_time_sec = None
        attempt.test_page_timing_json = page_timing
    return attempts


def _tutoring_output_metrics(
    result: dict[str, Any],
) -> dict[str, int]:
    material = str(result.get("tutor_message") or "")
    return {
        **tutoring_material_length_metrics(result),
        "paragraph_count": len([block for block in re.split(r"\n\s*\n", material.strip()) if block.strip()]),
        "bullet_count": len(re.findall(r"(?m)^\s*(?:[-*+] |\d+[.)] )", material)),
    }


def _effective_request_with_instruction_audit(
    request_audit: dict[str, Any],
    generation_audit: dict[str, Any] | None,
) -> dict[str, Any]:
    """Join provider-side prompt audit with the server-side route audit."""
    effective_request = dict(request_audit)
    if generation_audit:
        for key in (
            "instruction_route",
            "question_route_version",
            "interaction_history",
            "term_slug",
            "session_index",
            "turn_index",
            "problem_variant_key",
            "problem_variant_index",
            "actual_ai_input",
        ):
            if key in generation_audit:
                if key == "actual_ai_input" and effective_request.get(key) is not None:
                    continue
                effective_request[key] = generation_audit[key]
    return effective_request


async def _ai_call(db: Session, purpose: str, payload: dict[str, Any]) -> dict[str, Any]:
    model, reasoning_effort, fast_mode = current_ai_runtime_settings()
    backend = get_ai_backend(reasoning_effort=reasoning_effort, model=model, fast_mode=fast_mode)
    # Generation provenance is server-side audit metadata.  Keep it in the
    # database log, but never send it to the model as part of the teaching
    # contract or prompt input.
    generation_audit = payload.get("_generation_audit")
    backend_payload = {key: value for key, value in payload.items() if key != "_generation_audit"}
    participant = db.get(Participant, backend_payload.get("participant_id")) if backend_payload.get("participant_id") else None
    experiment_context = {
        "experiment_spec_version": participant.experiment_spec_version if participant else CURRENT_EXPERIMENT_SPEC_VERSION,
        "protocol_id": participant.protocol_id if participant else CURRENT_PROTOCOL_ID,
    }
    backend_payload["_experiment_context"] = experiment_context
    logged_payload = {
        **backend_payload,
        "reasoning_effort": reasoning_effort,
        "fast_mode": fast_mode,
        "service_tier": "fast" if fast_mode else "default",
        **experiment_context,
        "model": model,
        "study_settings_reference": {
            "model": STUDY_MODEL,
            "reasoning_effort": STUDY_REASONING_EFFORT,
        },
        "study_settings_match": model == STUDY_MODEL and reasoning_effort == STUDY_REASONING_EFFORT,
        "question_route_version": SHARED_QUESTION_ROUTE_VERSION,
        "interaction_history_audit": interaction_history_audit(backend_payload),
        "input_projection": project_model_payload(backend_payload, proposed=backend_payload.get("group_condition", "proposed") == "proposed", feedback=purpose != "generate_tutoring_turn"),
    }
    if generation_audit is not None:
        logged_payload["generation_audit"] = generation_audit
    started = datetime.now(UTC)
    try:
        result = await getattr(backend, purpose)(backend_payload)
        raw_text = getattr(result, "raw_text", None)
        request_audit = getattr(result, "request_audit", None)
        result = dict(result)
        latency = int((datetime.now(UTC) - started).total_seconds() * 1000)
        if purpose == "generate_tutoring_turn":
            result["output_metrics"] = _tutoring_output_metrics(result)
        if request_audit is not None:
            logged_payload["effective_request"] = _effective_request_with_instruction_audit(
                request_audit,
                generation_audit if isinstance(generation_audit, dict) else None,
            )
        _record_ai_log(
            db,
            AICallLog(
                provider=backend.provider,
                fallback_provider=result.pop("_fallback_provider", None),
                purpose=purpose,
                request_payload=logged_payload,
                response_payload=result,
                raw_text=raw_text,
                status="success",
                latency_ms=latency,
            ),
        )
        return result
    except CodexAppServerError as exc:
        latency = int((datetime.now(UTC) - started).total_seconds() * 1000)
        if exc.request_audit is not None:
            logged_payload["effective_request"] = _effective_request_with_instruction_audit(
                exc.request_audit,
                generation_audit if isinstance(generation_audit, dict) else None,
            )
        _record_ai_log(
            db,
            AICallLog(
                provider=getattr(backend, "provider", "unknown"),
                purpose=purpose,
                request_payload=logged_payload,
                raw_text=exc.raw_text,
                status="failed",
                error_code=exc.code,
                error_message=exc.detail,
                latency_ms=latency,
            ),
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": exc.code,
                "message": exc.user_message,
                "hint": "ルート`.env`のCODEX_APP_SERVER_URLとCODEX_APP_SERVER_LISTEN_URLを確認し、scripts/start-codex-app-server.shまたは.ps1でCodex app-serverを起動して、Codex/ChatGPTログイン状態を確認してください。",
            },
        ) from exc
    except Exception as exc:
        request_audit = getattr(exc, "request_audit", None)
        if request_audit is not None:
            logged_payload["effective_request"] = _effective_request_with_instruction_audit(
                request_audit,
                generation_audit if isinstance(generation_audit, dict) else None,
            )
        _record_ai_log(
            db,
            AICallLog(
                provider=getattr(backend, "provider", "unknown"),
                purpose=purpose,
                request_payload=logged_payload,
                status="failed",
                error_code="ai_call_failed",
                error_message=str(exc),
            ),
        )
        raise


def _record_ai_log(db: Session, log: AICallLog) -> None:
    """Keep AI logs in the owning idempotent transaction when one is active."""
    participant_id = (log.request_payload or {}).get("participant_id")
    if participant_id and db.query(Participant.id).filter_by(id=participant_id).with_for_update().first() is None:
        raise HTTPException(404, "参加者が見つかりません。")
    if db.info.get("defer_commits"):
        db.info.setdefault("deferred_ai_logs", []).append(log)
        return
    db.add(log)
    db.commit()


def _selected_options(db: Session, attempt: Attempt) -> list[QuestionOption]:
    option_ids = attempt.selected_option_ids or []
    if not option_ids:
        return []
    options = db.query(QuestionOption).filter(QuestionOption.id.in_(option_ids)).all()
    by_id = {option.id: option for option in options}
    return [by_id[option_id] for option_id in option_ids if option_id in by_id]


def _selected_option_label_text(options: list[QuestionOption]) -> str | None:
    return " / ".join(option.option_label for option in options) if options else None


def _fixed_attempt_result(options: list[QuestionOption]) -> dict[str, Any]:
    is_correct, misconception_type, status = _classify_selected_options(options)
    return {
        "is_correct": is_correct,
        "score": 1.0 if is_correct else 0.0,
        "diagnosed_status": status,
        "misconception_type": misconception_type,
        "diagnosis_confidence": 0.95,
        "natural_language_diagnosis": "正しい構造を選択できています。" if is_correct else ("基本知識が不足している可能性があります。" if status == "unknown" else "選択内容に誤った捉え方が含まれています。"),
        "recommended_teaching_strategy": None if is_correct else strategy_for(misconception_type, status, "proposed"),
    }


def _public_summary(text: str | None) -> str:
    cleaned = text or "この用語を重点的に確認します。"
    cleaned = re.sub(r"理由記述(や自信度)?(も)?ないため、?", "", cleaned)
    cleaned = re.sub(r"理由記述(や自信度)?(も)?ないので、?", "", cleaned)
    cleaned = re.sub(r"理由記述や自信度", "回答内容", cleaned)
    cleaned = re.sub(r"理由記述", "回答内容", cleaned)
    cleaned = re.sub(r"自信度", "", cleaned)
    cleaned = re.sub(r"、{2,}", "、", cleaned)
    cleaned = re.sub(r"。{2,}", "。", cleaned)
    return cleaned.strip("、 ") or "この用語を重点的に確認します。"


def _priority(attempt: Attempt) -> tuple[float, str]:
    term_order_bonus = 0
    if attempt.diagnosed_status == "misconception":
        score = 80 + term_order_bonus
        if attempt.misconception_type == "M3":
            score += 10
        return score, f"{attempt.misconception_type}を概念変化で確認"
    if attempt.diagnosed_status == "unknown":
        return 70 + term_order_bonus, "豊富化で基礎理解を確認"
    return 10 + term_order_bonus, "正解記録"


async def diagnose_pretest(db: Session, participant_id: str) -> int:
    participant = get_participant(db, participant_id, for_update=True)
    _assert_participant_active(participant)
    _assert_phase_available(participant, "pretest")
    attempts = db.query(Attempt).filter_by(participant_id=participant.id, phase="pretest").all()
    if not attempts:
        raise HTTPException(status_code=400, detail="pretest attempts not found")
    active_term_ids = {term.id for term in _active_test_terms(db, participant)}
    if len(attempts) != len(active_term_ids) * (len(question_numbers(participant)) if uses_split(participant) else 1) or {attempt.term_id for attempt in attempts} != active_term_ids:
        raise HTTPException(status_code=400, detail="pretest attempts are incomplete")
    if uses_split(participant):
        expected_ids = {row["question_id"] for row in question_payloads(db, participant.id, "pretest")}
        if {attempt.question_id for attempt in attempts} != expected_ids:
            raise HTTPException(status_code=400, detail="pretest attempts are incomplete")
    if pending_question_review(db, participant.id, "pretest") is not None:
        raise HTTPException(status_code=409, detail="用語ごとの答え合わせを確認してから進んでください。")
    if any(attempt.is_correct is not None for attempt in attempts):
        raise HTTPException(status_code=409, detail="pretest has already been diagnosed")

    scored_attempts: list[Attempt] = []
    for attempt in attempts:
        question = db.get(Question, attempt.question_id)
        if not question or ("multi_select" not in question.question_type and question.question_type != "split_single"):
            raise HTTPException(status_code=400, detail="unsupported question type")
        result = _fixed_attempt_result(_selected_options(db, attempt))
        if participant.group_condition == "control":
            result["recommended_teaching_strategy"] = "general_explanation"
        attempt.is_correct = result["is_correct"]
        attempt.score = 1.0 if result["is_correct"] else 0.0
        attempt.diagnosed_status = result["diagnosed_status"]
        attempt.misconception_type = result["misconception_type"]
        attempt.misconception_confidence = result["diagnosis_confidence"]
        attempt.natural_language_diagnosis = result["natural_language_diagnosis"]
        state = db.query(LearnerState).filter_by(participant_id=participant.id, term_id=attempt.term_id).one_or_none()
        if not state:
            state = LearnerState(participant_id=participant.id, term_id=attempt.term_id, current_status=result["diagnosed_status"], primary_misconception=result["misconception_type"], teaching_strategy=result["recommended_teaching_strategy"], last_attempt_id=attempt.id, state_summary=result["natural_language_diagnosis"])
            db.add(state)
            db.flush()
        scored_attempts.append(attempt)
    _commit(db)

    for attempt in scored_attempts:
        existing = db.query(TermAssignment).filter_by(participant_id=participant.id, term_id=attempt.term_id).one_or_none()
        score, reason = _priority(attempt)
        if not existing:
            db.add(TermAssignment(participant_id=participant.id, term_id=attempt.term_id, group_condition=participant.group_condition, priority_score=score, selection_reason=reason))
            db.flush()
        else:
            existing.priority_score = score
            existing.selection_reason = reason
    _commit(db)

    assignments = (
        db.query(TermAssignment)
        .join(Term, TermAssignment.term_id == Term.id)
        .filter(
            TermAssignment.participant_id == participant.id,
            Term.is_active.is_(True),
            Term.slug.in_(_test_term_slugs(participant)),
        )
        .order_by(Term.display_order.asc())
        .all()
    )
    latest_attempt_by_term = {attempt.term_id: attempt for attempt in scored_attempts}
    for index, assignment in enumerate(assignments):
        latest_attempt = latest_attempt_by_term.get(assignment.term_id)
        assignment.is_learning_target = bool(latest_attempt and not latest_attempt.is_correct and index < get_settings().max_learning_targets)
    remaining = sum(1 for assignment in assignments if assignment.is_learning_target)
    pretest_is_perfect = bool(scored_attempts) and all(attempt.is_correct is True for attempt in scored_attempts)
    participant.current_step = "survey" if pretest_is_perfect else "learning_targets" if remaining else "final_test"
    if uses_split(participant):
        remaining = len(_reset_test_learning_targets(db, participant, scored_attempts))
        if pretest_is_perfect:
            participant.current_step = "survey"
        elif participant_test_content_mode(participant) == FOUR_TOPIC_FUNDAMENTALS:
            if remaining == 0:
                remaining = len(_set_four_topic_learning_targets(db, participant))
            participant.current_step = "learning_targets"
        else:
            participant.current_step = "learning_targets" if remaining else "final_test"
    _commit(db)
    return remaining


def learning_targets(db: Session, participant_id: str) -> list[dict[str, Any]]:
    participant = get_participant(db, participant_id)
    rows = (
        db.query(TermAssignment, Term, LearnerState)
        .join(Term, TermAssignment.term_id == Term.id)
        .join(LearnerState, (LearnerState.term_id == Term.id) & (LearnerState.participant_id == participant.id))
        .filter(
            TermAssignment.participant_id == participant.id,
            TermAssignment.is_learning_target.is_(True),
            Term.is_active.is_(True),
            Term.slug.in_(_test_term_slugs(participant)),
        )
        # Priority remains an analysis/selection value, but the participant
        # follows the same term order as the pretest and retest.
        .order_by(Term.display_order.asc())
        .all()
    )

    def learner_summary(state: LearnerState) -> str:
        if state.current_status == "unknown":
            return "基本知識が不足している可能性があります。"
        if participant.group_condition == "proposed":
            if state.primary_misconception == "M3":
                return "概念の分類や位置づけに関する捉え方を見直します。"
            if state.primary_misconception == "M1":
                return "概念についての個別の説明に関する捉え方を見直します。"
        return _public_summary(state.state_summary)

    def target_stage(state: LearnerState) -> str:
        return _learning_stage_label_for_state(state)

    return [
        {
            "term_slug": term.slug,
            "term_label": term.label,
            "summary_for_learner": learner_summary(state),
            "current_stage_for_display": target_stage(state),
        }
        for _, term, state in rows
    ]


def pretest_results(db: Session, participant_id: str) -> list[dict[str, Any]]:
    """Return participant-safe results for the completed pretest.

    The stored Attempt fields remain the source of truth. This projection deliberately
    omits misconception labels and other diagnostic details from the participant API.
    """
    participant = get_participant(db, participant_id)
    if uses_split(participant):
        attempts = db.query(Attempt).filter_by(participant_id=participant.id, phase="pretest").all()
        return _split_public_results(db, participant, attempts)
    target_rows = learning_targets(db, participant_id)
    targets_by_slug = {row["term_slug"]: row for row in target_rows}
    terms = (
        db.query(Term)
        .filter(Term.slug.in_(_test_term_slugs(participant)), Term.is_active.is_(True))
        .order_by(Term.display_order)
        .all()
    )
    attempts = (
        db.query(Attempt)
        .filter(Attempt.participant_id == participant.id, Attempt.phase == "pretest")
        .order_by(Attempt.created_at.desc(), Attempt.id.desc())
        .all()
    )
    latest_attempt_by_term: dict[str, Attempt] = {}
    for attempt in attempts:
        latest_attempt_by_term.setdefault(attempt.term_id, attempt)

    results: list[dict[str, Any]] = []
    for term in terms:
        attempt = latest_attempt_by_term.get(term.id)
        target = targets_by_slug.get(term.slug)
        if attempt is None:
            result_label = "未回答"
            result_summary = "事前テストの結果を確認できません。"
            is_correct: bool | None = None
        elif attempt.is_correct:
            result_label = "正解"
            result_summary = "正しい構造を選択できています。"
            is_correct = True
        else:
            result_label = "不正解"
            result_summary = target["summary_for_learner"] if target else (
                "基本知識が不足している可能性があります。"
                if attempt.diagnosed_status == "unknown"
                else "選択内容に誤った捉え方が含まれています。"
            )
            is_correct = False
        results.append(
            {
                "term_slug": term.slug,
                "term_label": term.label,
                "is_correct": is_correct,
                "result_label": result_label,
                "result_summary": result_summary,
                "is_learning_target": bool(target),
            }
        )
    return results


def _public_selected_options(db: Session, attempt: Attempt) -> list[dict[str, str]]:
    """Return only the option text the participant selected for a test result."""
    selected_ids = attempt.selected_option_ids or []
    selected_ids = [option_id for option_id in selected_ids if option_id]
    if not selected_ids:
        return []

    options = db.query(QuestionOption).filter(QuestionOption.id.in_(selected_ids)).all()
    options_by_id = {option.id: option for option in options}
    snapshots = {
        row.get("option_id"): row
        for row in (attempt.option_order_snapshot or [])
        if isinstance(row, dict) and row.get("option_id")
    }
    participant = db.get(Participant, attempt.participant_id)
    if can_resume(participant) and any(not (snapshots.get(oid) or {}).get("label") for oid in selected_ids):
        question = db.get(Question, attempt.question_id)
        for row in _displayed_options(db, participant, question):
            saved = {key: value for key, value in (snapshots.get(row["option_id"]) or {}).items() if value is not None}
            snapshots[row["option_id"]] = {**row, **saved}
    selected: list[dict[str, str]] = []
    for option_id in selected_ids:
        snapshot = snapshots.get(option_id)
        option = options_by_id.get(option_id)
        if snapshot:
            selected.append(
                {
                    "label": str(snapshot.get("label") or (option.option_label if option else "")),
                    "body": str(snapshot.get("body") or (option.body if option else "")),
                }
            )
        elif option:
            selected.append({"label": option.option_label, "body": option.body})
    return selected


def _test_result_question(
    db: Session,
    participant: Participant,
    term: Term,
    test_round: str,
    phase: str,
) -> Question | None:
    historical_banks = historical_assessment_bank_versions_for(participant)
    uses_scenario_bank = historical_banks is not None or can_resume(participant)
    expected_variant: str | None = None
    if test_round == "test":
        expected_variant = "pretest_v1"
    elif phase == "final_test":
        expected_variant = "retest_v1"
    elif phase == "retest":
        round_number = _round_number(test_round)
        if round_number is not None:
            has_final_test = not uses_scenario_bank and db.query(Attempt.id).filter_by(participant_id=participant.id, phase="final_test").first() is not None
            variant_number = max(
                1,
                min(
                    ASSESSMENT_VARIANT_COUNTS["retest"] if uses_scenario_bank else 5,
                    round_number - (1 if has_final_test else 0),
                ),
            )
            expected_variant = f"retest_v{variant_number}"

    if expected_variant and uses_split(participant):
        expected_variant = f"{expected_variant}_q{question_numbers(participant)[0]}"

    query = (
        db.query(Question)
        .filter(
            Question.term_id == term.id,
            Question.phase == phase,
        )
        .order_by(Question.created_at.desc(), Question.variant_key)
    )
    if uses_scenario_bank:
        if can_resume(participant):
            try:
                bank_version = assessment_bank_for_participant(participant)
            except ValueError as exc:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "error_code": "assessment_bank_unavailable",
                        "message": "参加者の問題版を確認できません。管理者に連絡してください。",
                    },
                ) from exc
        else:
            bank_version = (historical_banks or {}).get("standard")
        if bank_version is None:
            return None
        query = query.filter(Question.construct_key == assessment_construct_key(term.slug, phase, bank_version=bank_version))
        if can_resume(participant):
            query = query.filter(Question.is_active.is_(True))
    else:
        bank_versions = set(ASSESSMENT_BANK_VERSIONS.values())
        for banks in HISTORICAL_ASSESSMENT_BANK_VERSIONS.values():
            bank_versions.update(banks.values())
        for banks in HISTORICAL_ASSESSMENT_BANK_PROTOCOL_VERSIONS.values():
            bank_versions.update(banks.values())
        for bank_version in bank_versions:
            query = query.filter(~Question.construct_key.endswith(bank_version))
    candidates = query.all()
    if expected_variant:
        return next((question for question in candidates if question.variant_key == expected_variant), None)
    return candidates[0] if candidates else None


def latest_test_results(db: Session, participant_id: str) -> dict[str, Any]:
    """Return the latest test round without exposing the correct answer."""
    participant = get_participant(db, participant_id)
    attempts = (
        db.query(Attempt)
        .filter(Attempt.participant_id == participant.id, Attempt.phase.in_(TEST_PHASES))
        .all()
    )
    grouped: dict[str, list[Attempt]] = {}
    for attempt in attempts:
        grouped.setdefault(_attempt_test_round(attempt), []).append(attempt)
    if not grouped:
        return {"test_round": None, "test_round_label": None, "results": []}

    def event_key(attempt: Attempt) -> tuple[datetime, datetime, str]:
        return (attempt.answered_at or attempt.created_at, attempt.created_at, attempt.id)

    def round_key(test_round: str) -> tuple[Any, ...]:
        round_attempts = grouped[test_round]
        latest = max(round_attempts, key=event_key)
        return (*_round_sort_key(test_round, latest.phase, latest.attempt_index), event_key(latest))

    selected_round = max(grouped, key=round_key)
    selected_attempts = grouped[selected_round]
    if uses_split(participant):
        return {"test_round": selected_round, "test_round_label": _test_round_display_label(selected_round), "results": _split_public_results(db, participant, selected_attempts)}
    latest_by_term: dict[str, Attempt] = {}
    for attempt in sorted(selected_attempts, key=event_key, reverse=True):
        latest_by_term.setdefault(attempt.term_id, attempt)
    latest_attempt = max(selected_attempts, key=event_key)
    result_phase = latest_attempt.phase
    targets_by_slug = {row["term_slug"]: row for row in learning_targets(db, participant_id)}
    results: list[dict[str, Any]] = []

    for term in _active_test_terms(db, participant):
        attempt = latest_by_term.get(term.id)
        question = db.get(Question, attempt.question_id) if attempt else _test_result_question(db, participant, term, selected_round, result_phase)
        selected_options = _public_selected_options(db, attempt) if attempt else []
        is_correct = attempt.is_correct if attempt else None
        if is_correct is True:
            result_label = "正解"
        elif is_correct is False:
            result_label = "不正解"
        else:
            result_label = "未回答"
        results.append(
            {
                "term_slug": term.slug,
                "term_label": term.label,
                "question_body": (attempt.question_body_snapshot if attempt else None) or (question.body if question else None),
                "selected_options": selected_options,
                "is_correct": is_correct,
                "result_label": result_label,
                "is_learning_target": term.slug in targets_by_slug,
            }
        )

    return {
        "test_round": selected_round,
        "test_round_label": _test_round_display_label(selected_round),
        "results": results,
    }


def _split_public_results(db: Session, participant: Participant, attempts: list[Attempt]) -> list[dict[str, Any]]:
    targets = {row["term_slug"] for row in learning_targets(db, participant.id)}
    questions = split_questions_for_attempts(db, attempts)
    rows = []
    for attempt in attempts:
        question = questions[attempt.question_id]
        term = db.get(Term, attempt.term_id)
        number = parse_split_variant(question.variant_key)[1]
        rows.append({"question_id": question.id, "term_slug": term.slug, "term_label": f"{term.label}・設問{number}", "question_number": number,
                     "question_body": attempt.question_body_snapshot or question.body, "selected_options": _public_selected_options(db, attempt),
                     "is_correct": attempt.is_correct, "result_label": "正解" if attempt.is_correct else "不正解", "result_summary": "回答結果", "is_learning_target": term.slug in targets})
    term_order = _test_term_order(participant)
    return sorted(rows, key=lambda r: (term_order.get(r["term_slug"], 99), r["question_number"]))


def create_tutor_session(db: Session, participant_id: str, term_slug: str) -> TutorSession:
    participant = get_participant(db, participant_id, for_update=True)
    term = db.query(Term).filter_by(slug=term_slug).one_or_none()
    if not term or not term.is_active:
        raise HTTPException(status_code=404, detail="term not found")
    _assert_learning_available(participant)
    assignment = db.query(TermAssignment).filter_by(participant_id=participant.id, term_id=term.id).one_or_none()
    if participant.current_step == "learning_targets" and (not assignment or not assignment.is_learning_target):
        raise HTTPException(status_code=409, detail="この用語は現在の学習対象ではありません。")
    existing = (
        db.query(TutorSession)
        .filter_by(participant_id=participant.id, term_id=term.id, ended_at=None)
        .order_by(TutorSession.started_at.desc())
        .first()
    )
    if existing:
        return existing
    count = db.query(func.count(TutorSession.id)).filter_by(participant_id=participant.id, term_id=term.id).scalar() or 0
    session = TutorSession(participant_id=participant.id, term_id=term.id, session_index=count + 1, group_condition=participant.group_condition)
    db.add(session)
    _commit(db)
    db.refresh(session)
    return session


def _predicted_history_entry(turn: TutorTurn, predicted_answer: dict[str, Any]) -> dict[str, Any]:
    meta = _practice_meta(turn)
    grading = predicted_answer["grading_json"]
    stage = grading.get("learning_stage") or meta.get("learning_stage") or "conceptual_change"
    return {
        "turn_id": turn.id,
        "turn_index": turn.turn_index,
        "learning_stage": stage,
        "label": grading.get("component_term") or meta.get("component_term") or LEARNING_STAGE_LABELS.get(stage, "概念変化"),
        "component_term": grading.get("component_term") or meta.get("component_term"),
        "misconception_type": grading.get("learning_misconception_type"),
        "confidence": grading.get("learning_misconception_confidence"),
        "reason": grading.get("learning_misconception_reason"),
        "is_sufficient": grading.get("is_sufficient"),
    }


def _tutoring_generation_context(
    db: Session,
    session: TutorSession,
    participant: Participant,
    *,
    predicted_answer: dict[str, Any] | None = None,
    generation_origin: str = "interactive",
    prefetch_audit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the shared generation contract without mutating answer state."""
    assert_current_experiment(participant)
    term = db.get(Term, session.term_id)
    if not term:
        raise HTTPException(status_code=404, detail="term not found")
    state = db.query(LearnerState).filter_by(participant_id=participant.id, term_id=term.id).one()
    pretest_attempt = None
    if participant.group_condition == "proposed":
        pretest_attempt = (
            db.query(Attempt)
            .filter_by(participant_id=participant.id, term_id=term.id, phase="pretest")
            .order_by(Attempt.created_at.desc(), Attempt.attempt_index.desc())
            .first()
        )
    turn_count = db.query(func.count(TutorTurn.id)).filter_by(tutor_session_id=session.id).scalar() or 0
    turn_index = turn_count + 1
    learning_variant_index = min(max(session.session_index, 1), LEARNING_SESSION_VARIANT_COUNT)
    position = _learning_position(db, session, term, participant)
    misconception_history = session_misconception_history(db, session.id) if participant.group_condition == "proposed" else []
    state_current_status = state.current_status
    state_primary_misconception = state.primary_misconception

    if predicted_answer is not None:
        # Project the fixed grading result without writing it before feedback
        # generation succeeds. The detached turn is used only for prompt text.
        predicted_stage = predicted_answer.get("next_learning_stage")
        if predicted_stage not in {"enrichment", "conceptual_change"}:
            raise HTTPException(status_code=400, detail="invalid next learning stage")
        position = {
            **position,
            "learning_stage": predicted_stage,
            "learning_stage_label": LEARNING_STAGE_LABELS[predicted_stage],
        }
        if participant.group_condition == "proposed":
            misconception_history = [
                *misconception_history,
                _predicted_history_entry(predicted_answer["turn"], predicted_answer),
            ]
            state_current_status = predicted_answer["diagnosed_status"]
            state_primary_misconception = predicted_answer["learning_misconception_type"]

    if position["learning_stage"] == "final_feedback":
        raise HTTPException(status_code=400, detail="learning session already completed")

    if participant.group_condition == "control":
        previous_learning_misconception = None
        effective_misconception = None
        effective_status = None
        effective_strategy = "general_explanation"
        active_misconception_type = None
    else:
        previous_learning_misconception = misconception_history[-1] if misconception_history else None
        effective_misconception = (previous_learning_misconception or {}).get("misconception_type") or state_primary_misconception
        effective_status = "unknown" if effective_misconception == "unknown" else ("misconception" if effective_misconception else state_current_status)
        effective_strategy = strategy_for(effective_misconception, effective_status, participant.group_condition)
        active_misconception_type = effective_misconception
        if not active_misconception_type and position["learning_stage"] == "enrichment":
            active_misconception_type = "unknown"

    learning_content_version = participant.learning_content_version
    spec = split_learning_spec(db, participant, term) if uses_split(participant) else _learning_question_spec(
        term.slug,
        position["learning_stage"],
        learning_variant_index,
        content_version=learning_content_version,
    )
    previous_turn = (
        db.query(TutorTurn)
        .filter_by(tutor_session_id=session.id)
        .order_by(TutorTurn.turn_index.desc())
        .first()
    )
    previous_question = previous_turn.practice_question_json if previous_turn else None
    saved_options = (
        previous_question.get("options")
        if isinstance(previous_question, dict)
        and previous_question.get("learning_variant_index") == learning_variant_index
        else None
    )
    practice_question = {
        "body": spec["body"],
        "question_type": spec["question_type"],
        "options": ([o for g in spec["questions"] for o in g["options"]] if uses_split(participant) else saved_options or _public_learning_options(
            spec,
            participant,
            term.slug,
            position["learning_stage"],
            learning_variant_index,
        )),
        "selection_mode": spec.get("selection_mode", "multiple"),
        "min_selections": spec.get("min_selections", 3),
        "max_selections": spec.get("max_selections", 3),
        "variant_key": spec["variant_key"],
        "learning_variant_index": learning_variant_index,
        "learning_content_version": learning_content_version,
    }
    if uses_split(participant):
        practice_question.update({"questions": spec["questions"], "source_spec": spec})
    common_payload = {
        "participant_id": participant.id,
        "group_condition": participant.group_condition,
        "term": {"slug": term.slug, "label": term.label, "description": term.description},
        "component_terms": _component_terms(term.slug, term.label),
        "prompt_contract_version": PROMPT_CONTRACT_VERSION,
        "taxonomy_version": TAXONOMY_VERSION,
        "rag_context": _rag_context(
            term.slug,
            term.label,
            term.description,
        ),
        "interaction_history": build_interaction_history(db, participant.id, term.id, projected_answer=predicted_answer),
    }
    if normalize_learning_material_glossary_mode(participant.learning_material_glossary_mode) == INTEGRATED_MATERIAL:
        common_payload["glossary_reference"] = glossary_reference()
    if participant.group_condition == "proposed":
        selected_pretest_options = _selected_options(db, pretest_attempt) if pretest_attempt else []
        pretest_targets = _pretest_teaching_targets(
            term.slug,
            selected_pretest_options,
            bank_version=assessment_bank_for_participant(participant),
        )
        primary_pretest_target = _primary_pretest_target(pretest_targets, active_misconception_type)
        diagnostic_options = [
            {
                "label": option.option_label,
                "body": option.body,
                "initial_misconception_type": option.misconception_type,
                "claim_id": next(
                    (target["claim_id"] for target in pretest_targets if target["option_label"] == option.option_label),
                    None,
                ),
            }
            for option in selected_pretest_options
        ] if pretest_attempt else []
        payload = {
            **common_payload,
            "learning_stage": position["learning_stage"],
            "learning_stage_label": position["learning_stage_label"],
            "taxonomy_version": TAXONOMY_VERSION,
            "prompt_contract_version": PROMPT_CONTRACT_VERSION,
            "pretest_target": primary_pretest_target,
            "pretest_targets": pretest_targets,
            "learner_state": {
                "current_status": state_current_status,
                "primary_misconception": state_primary_misconception,
                "teaching_strategy": effective_strategy,
                "recurrence_count": state.recurrence_count,
            },
            "previous_diagnosis_for_learner": state.state_summary,
            "previous_learning_misconception": previous_learning_misconception,
            "session_misconception_history": misconception_history,
            "misconception_teaching_guidance": _misconception_teaching_guidance(active_misconception_type),
            "misconception_taxonomy": taxonomy_for_prompt(),
            "active_misconception_type": active_misconception_type,
            "mandatory_teaching_elements": mandatory_element_requirements(active_misconception_type),
            "diagnostic_evidence": {
                "selected_options": diagnostic_options,
                "diagnosed_type": active_misconception_type,
                "pretest_targets": pretest_targets,
            },
        }
    else:
        payload = common_payload
    if uses_split(participant):
        scope, history, targets = generation_scope(db, participant, term)
        payload["learning_scope"] = scope
        payload["interaction_history"] = history
        if participant.group_condition == "proposed":
            payload["pretest_targets"] = targets
            payload["pretest_target"] = _primary_pretest_target(targets, active_misconception_type)
            payload["diagnostic_evidence"] = {"selected_options": [{"label": t["option_label"], "body": t["observed_claim"]} for t in targets], "diagnosed_type": active_misconception_type, "pretest_targets": targets}
    instruction_route = "shared_history_diagnostic" if participant.group_condition == "proposed" else "shared_history_general"
    payload["_generation_audit"] = {
        "assessment_bank_version": assessment_bank_for_participant(participant),
        "origin": generation_origin,
        "prefetch": prefetch_audit,
        "instruction_route": instruction_route,
        "question_route_version": SHARED_QUESTION_ROUTE_VERSION,
        "interaction_history": interaction_history_audit(payload),
        "term_slug": term.slug,
        "session_index": session.session_index,
        "turn_index": turn_index,
        "problem_variant_key": spec["variant_key"],
        "problem_variant_index": learning_variant_index,
        "actual_ai_input": _actual_tutoring_input(payload, participant.group_condition),
        "learning_content_version": learning_content_version,
    }
    forbidden_material = [spec["expected_answer"], spec["body"]]
    forbidden_material.extend(
        option["body"] for option in spec.get("options") or [] if option.get("is_correct")
    )
    return {
        "session": session,
        "participant": participant,
        "term": term,
        "state": state,
        "position": position,
        "spec": spec,
        "practice_question": practice_question,
        "payload": payload,
        "forbidden_material": forbidden_material,
        "turn_count": turn_count,
        "turn_index": turn_index,
        "generation_origin": generation_origin,
        "prefetch_audit": prefetch_audit,
        "learning_content_version": learning_content_version,
    }


def _build_tutor_turn_plan(
    db: Session,
    session: TutorSession,
    participant: Participant,
    *,
    predicted_answer: dict[str, Any],
) -> TutorTurnGenerationPlan:
    """Freeze a projected next-turn request before the answer transaction commits."""
    context = _tutoring_generation_context(
        db,
        session,
        participant,
        predicted_answer=predicted_answer,
        generation_origin="same_session_prefetch",
    )
    return TutorTurnGenerationPlan(
        session_id=session.id,
        participant_id=participant.id,
        group_condition=participant.group_condition,
        turn_index=context["turn_count"] + 1,
        learner_prompt=context["spec"]["body"],
        practice_question=_merge_stage_meta(context["practice_question"], context["position"]),
        position=context["position"],
        payload=context["payload"],
        forbidden_material=context["forbidden_material"],
        generation_origin=context["generation_origin"],
        prefetch_audit=context.get("prefetch_audit"),
        learning_content_version=context["learning_content_version"],
    )


def _tutor_turn_from_generation(
    context: dict[str, Any] | TutorTurnGenerationPlan,
    result: dict[str, Any],
    mandatory_validation: dict[str, Any],
    *,
    material_generation_ms: int,
) -> TutorTurn:
    if isinstance(context, TutorTurnGenerationPlan):
        session_id = context.session_id
        group_condition = context.group_condition
        position = context.position
        learner_prompt = context.learner_prompt
        practice_question = context.practice_question
        turn_index = context.turn_index
        generation_origin = context.generation_origin
        prefetch_audit = context.prefetch_audit
        payload = context.payload
        learning_content_version = context.learning_content_version
    else:
        session_id = context["session"].id
        group_condition = context["participant"].group_condition
        position = context["position"]
        learner_prompt = context["spec"]["body"]
        practice_question = context["practice_question"]
        turn_index = context["turn_count"] + 1
        generation_origin = context.get("generation_origin", "interactive")
        prefetch_audit = context.get("prefetch_audit")
        payload = context["payload"]
        learning_content_version = context["learning_content_version"]
    instruction_audit = dict(payload.get("_generation_audit") or {})
    diagnosis = {
        "material_glossary": glossary_snapshot(result["tutor_message"]),
        "material_source": "ai",
        "material_generation_ms": material_generation_ms,
        "mandatory_elements": result.get("mandatory_elements"),
        "mandatory_elements_validation": mandatory_validation,
        "teaching_contract": result.get("teaching_contract"),
        "teaching_contract_validation": mandatory_validation.get("teaching_contract"),
        "material_length_metrics": mandatory_validation.get("material_length_metrics"),
        "material_structure_validation": mandatory_validation.get("material_structure"),
        "generation_validation": mandatory_validation,
        "generation_attempts": mandatory_validation.get("attempts"),
        "generation_calls": mandatory_validation.get("generation_calls"),
        "tutoring_output_metrics": result.get("output_metrics") or _tutoring_output_metrics(
            result,
        ),
        "group_condition": group_condition,
        "taxonomy_version": payload.get("taxonomy_version"),
        "prompt_contract_version": payload.get("prompt_contract_version"),
        "learning_content_version": learning_content_version,
        "generation_origin": generation_origin,
        "prefetch": prefetch_audit or {"state": "not_applicable", "reused": False},
        "instruction_route": instruction_audit.get("instruction_route"),
        "question_route_version": SHARED_QUESTION_ROUTE_VERSION,
        "interaction_history": interaction_history_audit(payload),
        "instruction_audit": instruction_audit,
    }
    return TutorTurn(
        tutor_session_id=session_id,
        turn_index=turn_index,
        teaching_strategy=result["teaching_strategy"],
        tutor_message=result["tutor_message"],
        learner_prompt=learner_prompt,
        practice_question_json=_merge_stage_meta(practice_question, position),
        diagnosis_json=diagnosis,
    )


def _prefetch_state(session: TutorSession) -> str:
    return session.prefetch_state or "none"


def _mark_prefetch_consumed(db: Session, session: TutorSession, turn: TutorTurn) -> None:
    consumed_at = now()
    session.prefetch_state = "consumed"
    session.prefetch_consumed_at = consumed_at
    diagnosis = dict(turn.diagnosis_json or {})
    prefetch = dict(diagnosis.get("prefetch") or {})
    prefetch.update({"state": "consumed", "reused": True, "consumed_at": consumed_at.isoformat()})
    diagnosis["prefetch"] = prefetch
    diagnosis["generation_origin"] = diagnosis.get("generation_origin") or "prefetch"
    turn.diagnosis_json = diagnosis
    _update_prefetch_ai_logs(db, session.id, disposition="consumed")
    _commit(db)


def _discard_prefetch_for_interactive_generation(
    db: Session,
    session: TutorSession,
    *,
    reason: str,
) -> dict[str, Any]:
    state_before = _prefetch_state(session)
    discarded_at = now()
    session.prefetch_state = "discarded"
    session.prefetch_discarded_at = discarded_at
    session.prefetch_error_code = reason
    # This transition must be visible to the worker before the synchronous
    # fallback awaits the AI, otherwise the worker could insert a stale v1.
    db.commit()
    return {
        "state_before": state_before,
        "state": "discarded",
        "source_session_id": session.prefetch_source_session_id,
        "waited": state_before in {"pending", "generating"},
        "reused": False,
        "discarded": True,
        "reason": reason,
        "discarded_at": discarded_at.isoformat(),
    }


def _latest_open_tutor_turn(db: Session, session_id: str) -> TutorTurn | None:
    return (
        db.query(TutorTurn)
        .filter_by(tutor_session_id=session_id, learner_response=None)
        .order_by(TutorTurn.turn_index.desc(), TutorTurn.created_at.desc())
        .first()
    )


def _reuse_open_tutor_turn(db: Session, session: TutorSession, turn: TutorTurn) -> TutorTurn:
    state = _prefetch_state(session)
    generation_origin = (turn.diagnosis_json or {}).get("generation_origin")
    if state != "consumed" and (state == "ready" or generation_origin == "prefetch"):
        _mark_prefetch_consumed(db, session, turn)
    return turn


async def generate_tutor_turn(db: Session, session_id: str) -> TutorTurn:
    session = db.get(TutorSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="session not found")
    participant = get_participant(db, session.participant_id, for_update=True)
    session = db.query(TutorSession).filter_by(id=session_id).with_for_update().one_or_none()
    if not session:
        raise HTTPException(status_code=404, detail="session not found")
    _assert_participant_active(participant)
    if session.ended_at is not None:
        raise HTTPException(status_code=409, detail="学習セッションは終了しています。")

    latest_open_turn = _latest_open_tutor_turn(db, session.id)
    if latest_open_turn:
        return _reuse_open_tutor_turn(db, session, latest_open_turn)

    turn_count = db.query(func.count(TutorTurn.id)).filter_by(tutor_session_id=session.id).scalar() or 0
    prefetch_audit = None
    state = _prefetch_state(session)
    if state in PREFETCH_WAITING_STATES:
        transition_audit = _discard_prefetch_for_interactive_generation(
            db,
            session,
            reason="interactive_generation_started",
        )
        # A prefetch is only a candidate for the first turn (v1).  If this
        # session already has a turn, keep the normal interactive audit for
        # subsequent adaptive turns even if a stale worker state remains.
        if turn_count == 0:
            prefetch_audit = transition_audit
        # The commit above expires the locked objects but retains the same
        # Session; subsequent reads use the current database snapshot.
        session = db.get(TutorSession, session_id)
        participant = get_participant(db, participant.id, for_update=True)
    elif turn_count == 0 and state in {"failed", "discarded"} and session.prefetch_source_session_id:
        prefetch_audit = {
            "state_before": state,
            "state": state,
            "source_session_id": session.prefetch_source_session_id,
            "waited": False,
            "reused": False,
            "discarded": state == "discarded",
            "reason": session.prefetch_error_code or "prefetch_unavailable",
        }

    # A prefetch worker may have committed its first turn after the initial
    # lookup but before the interactive path discarded its pending state.
    # Reuse that committed turn instead of counting it and generating v2.
    latest_open_turn = _latest_open_tutor_turn(db, session.id)
    if latest_open_turn:
        return _reuse_open_tutor_turn(db, session, latest_open_turn)

    context = _tutoring_generation_context(
        db,
        session,
        participant,
        generation_origin="interactive_fallback" if prefetch_audit else "interactive",
        prefetch_audit=prefetch_audit,
    )
    started = perf_counter()
    result, mandatory_validation = await _generate_validated_tutoring_turn(
        db,
        context["payload"],
        forbidden_strings=context["forbidden_material"],
    )
    turn = _tutor_turn_from_generation(
        context,
        result,
        mandatory_validation,
        material_generation_ms=int((perf_counter() - started) * 1000),
    )
    db.add(turn)
    _commit(db)
    db.refresh(turn)
    return turn


async def _run_tutor_turn_prefetch(handle: PrefetchHandle, plan: TutorTurnGenerationPlan) -> None:
    """Generate early and publish only after the answer request commits."""
    db = SessionLocal()
    try:
        assert_current_experiment(get_participant(db, plan.participant_id))
        started = perf_counter()
        result, mandatory_validation = await _generate_validated_tutoring_turn(
            db,
            plan.payload,
            forbidden_strings=plan.forbidden_material,
        )
        material_generation_ms = int((perf_counter() - started) * 1000)
        if not await handle.wait_for_decision():
            return

        db.expire_all()
        assert_current_experiment(get_participant(db, plan.participant_id))
        session = db.query(TutorSession).filter_by(id=plan.session_id).with_for_update().one_or_none()
        if session is None or session.ended_at is not None:
            return
        open_turn = (
            db.query(TutorTurn)
            .filter_by(tutor_session_id=plan.session_id, learner_response=None)
            .order_by(TutorTurn.turn_index.desc(), TutorTurn.created_at.desc())
            .first()
        )
        if open_turn is not None:
            return
        turn = _tutor_turn_from_generation(
            plan,
            result,
            mandatory_validation,
            material_generation_ms=material_generation_ms,
        )
        db.add(turn)
        db.commit()
    except asyncio.CancelledError:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
def prepare_prefetch_sessions(db: Session, participant_id: str, source_session_id: str) -> list[str]:
    """Create open pending sessions for every later learning target.

    This function only performs short database work.  It deliberately does
    not call the AI backend; each returned session is generated independently
    by the response-after worker.
    """
    participant = get_participant(db, participant_id)
    assert_current_experiment(participant)
    source_session = db.get(TutorSession, source_session_id)
    if not source_session or source_session.participant_id != participant.id or source_session.ended_at is not None:
        return []
    if participant.current_step != "learning_targets":
        return []

    source_term = db.get(Term, source_session.term_id)
    term_order = _test_term_order(participant)
    source_order = term_order.get(source_term.slug if source_term else "", -1)
    target_rows = learning_targets(db, participant.id)
    target_rows = sorted(
        (
            row for row in target_rows
            if term_order.get(row["term_slug"], -1) > source_order
        ),
        key=lambda row: term_order.get(row["term_slug"], 10_000),
    )
    prepared_ids: list[str] = []
    requested_at = now()
    for row in target_rows:
        term = db.query(Term).filter_by(slug=row["term_slug"]).one_or_none()
        if not term:
            continue
        existing = (
            db.query(TutorSession)
            .filter_by(participant_id=participant.id, term_id=term.id, ended_at=None)
            .order_by(TutorSession.started_at.desc())
            .first()
        )
        if existing:
            # A participant may have reached this term before the worker.  In
            # that case the interactive session wins and the worker must not
            # convert it into a prefetched session.
            if _prefetch_state(existing) == "pending" and existing.prefetch_source_session_id == source_session.id:
                prepared_ids.append(existing.id)
            continue
        count = db.query(func.count(TutorSession.id)).filter_by(participant_id=participant.id, term_id=term.id).scalar() or 0
        session = TutorSession(
            participant_id=participant.id,
            term_id=term.id,
            session_index=count + 1,
            group_condition=participant.group_condition,
            prefetch_state="pending",
            prefetch_source_session_id=source_session.id,
            prefetch_requested_at=requested_at,
        )
        db.add(session)
        db.flush()
        prepared_ids.append(session.id)
    if prepared_ids:
        db.commit()
    return prepared_ids


def _claim_prefetch_session(db: Session, session_id: str) -> bool:
    """Claim a pending session and release the transaction before AI awaits."""
    session = db.query(TutorSession).filter_by(id=session_id).with_for_update().one_or_none()
    if not session:
        return False
    participant = db.get(Participant, session.participant_id)
    if participant is not None:
        assert_current_experiment(participant)
    if _prefetch_state(session) != "pending" or session.ended_at is not None:
        return False
    assignment = db.query(TermAssignment).filter_by(participant_id=session.participant_id, term_id=session.term_id).one_or_none()
    if (
        not participant
        or participant.current_step != "learning_targets"
        or participant.completed_at is not None
        or not assignment
        or not assignment.is_learning_target
    ):
        session.prefetch_state = "discarded"
        session.prefetch_discarded_at = now()
        session.prefetch_error_code = "prefetch_not_current"
        session.ended_at = session.prefetch_discarded_at
        db.commit()
        return False
    session.prefetch_state = "generating"
    session.prefetch_generating_at = now()
    db.commit()
    return True


def _prefetch_generation_audit(session: TutorSession) -> dict[str, Any]:
    return {
        "state": "generating",
        "session_id": session.id,
        "source_session_id": session.prefetch_source_session_id,
        "generation_key": "initial-v1",
        "variant_policy": "v1",
        "waited": False,
        "reused": False,
        "discarded": False,
    }


def _prefetch_error_code(exc: Exception) -> str:
    if isinstance(exc, HTTPException):
        detail = exc.detail
        if isinstance(detail, dict) and detail.get("error_code"):
            return str(detail["error_code"])
        return f"http_{exc.status_code}"
    return "prefetch_generation_failed"


def _update_prefetch_ai_logs(
    db: Session,
    session_id: str,
    *,
    disposition: str,
    error_code: str | None = None,
) -> None:
    """Attach the final lifecycle disposition to server-side AI audit rows."""
    logs = (
        db.query(AICallLog)
        .filter(
            AICallLog.purpose == "generate_tutoring_turn",
            AICallLog.request_payload["generation_audit"]["prefetch"]["session_id"].as_string() == session_id,
        )
        .all()
    )
    for log in logs:
        generation_audit = (log.request_payload or {}).get("generation_audit") or {}
        prefetch = generation_audit.get("prefetch") or {}
        if prefetch.get("session_id") != session_id:
            continue
        response = dict(log.response_payload or {})
        response["prefetch_audit"] = {
            "session_id": session_id,
            "disposition": disposition,
            "error_code": error_code,
            "reused": disposition == "consumed",
        }
        log.response_payload = response


def _prefetch_session_is_eligible(db: Session, session: TutorSession) -> bool:
    participant = db.get(Participant, session.participant_id)
    if participant is not None:
        assert_current_experiment(participant)
    assignment = db.query(TermAssignment).filter_by(participant_id=session.participant_id, term_id=session.term_id).one_or_none()
    return bool(
        participant
        and participant.current_step == "learning_targets"
        and participant.completed_at is None
        and assignment
        and assignment.is_learning_target
        and session.ended_at is None
    )


async def generate_prefetched_tutor_turn(db: Session, session_id: str) -> bool:
    """Generate and persist one prefetched v1 turn without holding user locks."""
    if not _claim_prefetch_session(db, session_id):
        return False
    session = db.get(TutorSession, session_id)
    if not session:
        return False
    participant = db.get(Participant, session.participant_id)
    if not participant:
        return False
    generation_audit = _prefetch_generation_audit(session)
    try:
        # The claim commit above is complete before this read/AI await.  No
        # participant or tutor-session row lock is held while the backend runs.
        context = _tutoring_generation_context(
            db,
            session,
            participant,
            generation_origin="prefetch",
            prefetch_audit=generation_audit,
        )
        started = perf_counter()

        async def operation() -> tuple[dict[str, Any], dict[str, Any]]:
            return await _generate_validated_tutoring_turn(
                db,
                context["payload"],
                forbidden_strings=context["forbidden_material"],
            )

        generated = await run_idempotent(
            db,
            scope=f"prefetch_tutor_turn:{session_id}",
            key="initial-v1",
            participant_id=participant.id,
            request_data={"session_id": session_id, "variant_policy": "v1"},
            operation=operation,
        )
        if isinstance(generated, list):
            result, mandatory_validation = generated
        else:
            result, mandatory_validation = generated
        generation_ms = int((perf_counter() - started) * 1000)

        db.expire_all()
        final_session = db.query(TutorSession).filter_by(id=session_id).with_for_update().one_or_none()
        if not final_session or _prefetch_state(final_session) != "generating":
            _update_prefetch_ai_logs(db, session_id, disposition="discarded", error_code="interactive_generation_won_race")
            db.commit()
            return False
        if not _prefetch_session_is_eligible(db, final_session):
            final_session.prefetch_state = "discarded"
            final_session.prefetch_discarded_at = now()
            final_session.prefetch_error_code = "prefetch_not_current"
            final_session.ended_at = final_session.prefetch_discarded_at
            _update_prefetch_ai_logs(db, session_id, disposition="discarded", error_code="prefetch_not_current")
            db.commit()
            return False
        existing_turn = db.query(TutorTurn).filter_by(tutor_session_id=session_id).first()
        if existing_turn:
            final_session.prefetch_state = "discarded"
            final_session.prefetch_discarded_at = now()
            final_session.prefetch_error_code = "interactive_turn_exists"
            _update_prefetch_ai_logs(db, session_id, disposition="discarded", error_code="interactive_turn_exists")
            db.commit()
            return False

        ready_at = now()
        claimed_ready = (
            db.query(TutorSession)
            .filter_by(id=session_id, prefetch_state="generating")
            .update(
                {
                    TutorSession.prefetch_state: "ready",
                    TutorSession.prefetch_ready_at: ready_at,
                },
                synchronize_session=False,
            )
        )
        if claimed_ready != 1:
            _update_prefetch_ai_logs(
                db,
                session_id,
                disposition="discarded",
                error_code="interactive_generation_won_race",
            )
            db.commit()
            return False

        ready_audit = {
            **generation_audit,
            "state": "ready",
            "ready_at": ready_at.isoformat(),
        }
        context["prefetch_audit"] = ready_audit
        turn = _tutor_turn_from_generation(
            context,
            result,
            mandatory_validation,
            material_generation_ms=generation_ms,
        )
        db.add(turn)
        _update_prefetch_ai_logs(db, session_id, disposition="ready")
        db.commit()
        return True
    except Exception as exc:
        db.rollback()
        failed_session = db.query(TutorSession).filter_by(id=session_id).with_for_update().one_or_none()
        if failed_session:
            error_code = _prefetch_error_code(exc)
            if _prefetch_state(failed_session) == "generating":
                failed_session.prefetch_state = "failed"
                failed_session.prefetch_failed_at = now()
                failed_session.prefetch_error_code = error_code
            _update_prefetch_ai_logs(
                db,
                session_id,
                disposition="failed" if _prefetch_state(failed_session) == "failed" else "discarded",
                error_code=failed_session.prefetch_error_code or error_code,
            )
            db.commit()
        return False


def discard_unconsumed_prefetches(db: Session, participant_id: str, *, reason: str) -> int:
    assert_current_experiment(get_participant(db, participant_id))
    """Invalidate unused prefetched sessions at give-up and new rounds."""
    candidate_sessions = (
        db.query(TutorSession)
        .filter(
            TutorSession.participant_id == participant_id,
            TutorSession.ended_at.is_(None),
            TutorSession.prefetch_state.in_(sorted(PREFETCH_WAITING_STATES | {"failed", "discarded"})),
        )
        .all()
    )
    if not candidate_sessions:
        return 0

    # A failed/discarded prefetch session can continue as a normal interactive
    # session after synchronous fallback.  Only sessions whose turns are still
    # purely prefetched may be closed here; otherwise a new-round cleanup
    # would terminate an active learning session.
    candidate_ids = [session.id for session in candidate_sessions]
    turns = (
        db.query(TutorTurn)
        .filter(TutorTurn.tutor_session_id.in_(candidate_ids))
        .all()
    )
    interactive_session_ids = {
        turn.tutor_session_id
        for turn in turns
        if turn.learner_response is not None
        or turn.grading_json
        or (turn.diagnosis_json or {}).get("generation_origin") != "prefetch"
    }
    sessions = [session for session in candidate_sessions if session.id not in interactive_session_ids]
    discarded_at = now()
    for session in sessions:
        session.prefetch_state = "discarded"
        session.prefetch_discarded_at = discarded_at
        session.prefetch_error_code = reason
        session.ended_at = discarded_at
        _update_prefetch_ai_logs(db, session.id, disposition="discarded", error_code=reason)
    return len(sessions)

async def respond_tutor_turn(
    db: Session,
    turn_id: str,
    payload: dict[str, Any],
    *,
    prefetch_handle: PrefetchHandle | None = None,
) -> dict[str, Any]:
    turn = db.get(TutorTurn, turn_id)
    if not turn:
        raise HTTPException(status_code=404, detail="turn not found")
    session = db.get(TutorSession, turn.tutor_session_id)
    if not session:
        raise HTTPException(status_code=404, detail="session not found")
    participant = get_participant(db, session.participant_id, for_update=True)
    turn = db.query(TutorTurn).filter_by(id=turn_id).with_for_update().one_or_none()
    if not turn:
        raise HTTPException(status_code=404, detail="turn not found")
    session = db.get(TutorSession, turn.tutor_session_id)
    if not session:
        raise HTTPException(status_code=404, detail="session not found")
    _assert_participant_active(participant)
    if session.ended_at is not None:
        raise HTTPException(status_code=409, detail="学習セッションは終了しています。")
    if turn.learner_response is not None:
        raise idempotency_error(
            "answer_already_submitted",
            "この確認問題はすでに回答済みです。回答は変更できません。",
            turn_id=turn.id,
        )
    state = db.query(LearnerState).filter_by(participant_id=session.participant_id, term_id=session.term_id).one()
    saved_split_spec = require_confirmation_spec(turn.practice_question_json) if uses_split(participant) else None
    response = ""
    term = db.get(Term, session.term_id)
    meta = _practice_meta(turn)
    learning_stage = meta.get("learning_stage") or "conceptual_change"
    variant_index = int((turn.practice_question_json or {}).get("learning_variant_index") or 1)

    spec = saved_split_spec if uses_split(participant) else _learning_question_spec(
        term.slug,
        learning_stage,
        variant_index,
        content_version=participant.learning_content_version,
    )
    selected_options = _selected_learning_options(
        spec,
        payload.get("selected_option_ids"),
        (turn.practice_question_json or {}).get("options"),
    )
    if spec.get("selection_mode") == "multiple":
        _validate_multi_select_options(selected_options, len(selected_options))
    if spec.get("selection_mode") == "grouped_single":
        try:
            validate_confirmation(spec, selected_options)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    displayed_options = (turn.practice_question_json or {}).get("options")
    if isinstance(displayed_options, list) and displayed_options:
        displayed_by_id = {
            str(option["option_id"]): option
            for option in displayed_options
            if isinstance(option, dict) and option.get("option_id")
        }
        selected_option_ids = payload.get("selected_option_ids") or []
        selected_displays = [displayed_by_id.get(str(option_id)) for option_id in selected_option_ids]
        if any(not option or not option.get("label") for option in selected_displays):
            raise HTTPException(status_code=400, detail="invalid selected options")
        feedback_options = [
            {**option, "label": display["label"]}
            for option, display in zip(selected_options, selected_displays, strict=True)
        ]
    else:
        displayed_labels = {
            option["body"]: option["label"]
            for option in _public_learning_options(spec, participant, term.slug, learning_stage, variant_index)
        }
        feedback_options = [
            {**option, "label": displayed_labels.get(option["body"], option["label"])}
            for option in selected_options
        ]
    result = _fixed_feedback_for_options(feedback_options, spec)
    response = result.get("selected_option_body") or response

    is_sufficient = bool(result.get("is_sufficient"))
    learning_misconception_type = result.get("learning_misconception_type")
    if learning_misconception_type not in {"M1", "M3", "unknown", None}:
        learning_misconception_type = "unknown"
    learning_misconception_confidence = result.get("learning_misconception_confidence")
    learning_misconception_reason = result.get("learning_misconception_reason") or result.get("state_update_reason") or ""
    diagnosed_status = "stable_correct" if is_sufficient else ("unknown" if learning_misconception_type == "unknown" else "misconception")
    stage_completed = is_sufficient
    next_learning_stage = "final_feedback" if is_sufficient else _learning_stage_for_misconception(learning_misconception_type, diagnosed_status)
    answered_turn_count = (
        db.query(TutorTurn)
        .filter_by(tutor_session_id=session.id)
        .filter(TutorTurn.learner_response.is_not(None))
        .count()
    )
    attempts_used = answered_turn_count + 1
    # A learning session allows one confirmation response per term.
    attempt_limit_reached = not is_sufficient and attempts_used >= MAX_LEARNING_CONFIRMATION_ATTEMPTS
    session_completed = is_sufficient or attempt_limit_reached
    next_action = "move_next" if session_completed else "continue"
    target_rows_before_completion = learning_targets(db, participant.id) if session_completed else []

    grading_json = {
        "is_sufficient": is_sufficient,
        "selected_option_ids": [str(option_id) for option_id in (payload.get("selected_option_ids") or [])],
        "selected_option_body": result.get("selected_option_body") or response,
        "learning_stage": learning_stage,
        "stage_completed": stage_completed,
        "next_learning_stage": next_learning_stage,
        "diagnosed_status": diagnosed_status,
        "learning_misconception_type": learning_misconception_type,
        "learning_misconception_confidence": learning_misconception_confidence,
        "learning_misconception_reason": learning_misconception_reason,
        "instruction_route": (turn.diagnosis_json or {}).get("instruction_route") or (
            "shared_history_diagnostic" if participant.group_condition == "proposed" else "shared_history_general"
        ),
        "question_route_version": SHARED_QUESTION_ROUTE_VERSION,
        "ai_next_action": result.get("next_action"),
        "response_time_sec": payload.get("response_time_sec"),
        "material_source": (turn.diagnosis_json or {}).get("material_source"),
        "material_generation_ms": (turn.diagnosis_json or {}).get("material_generation_ms"),
    }
    if spec.get("selection_mode") == "grouped_single":
        grading_json["question_results"] = [{"question_id": o["question_id"], "selected_option_id": o["option_id"], "is_correct": bool(o["is_correct"]), "misconception_type": o["misconception_type"]} for o in selected_options]
    selected_explanation_options = [
        option for option in selected_options if is_sufficient or not option.get("is_correct")
    ]
    selected_explanation_bodies = [option.get("body", "") for option in selected_explanation_options if option.get("body")]
    explanation_payload = {
        "participant_id": participant.id,
        "group_condition": participant.group_condition,
        "term": {"slug": term.slug, "label": term.label, "description": term.description},
        "component_terms": _component_terms(term.slug, term.label),
        "prompt_contract_version": PROMPT_CONTRACT_VERSION,
        "taxonomy_version": TAXONOMY_VERSION,
        "interaction_history": build_interaction_history(db, participant.id, term.id),
        "question_body": spec["body"],
        "selected_option_body": " / ".join(selected_explanation_bodies),
        "selected_option_bodies": selected_explanation_bodies,
        "material": turn.tutor_message or "",
        "rag_context": _rag_context(
            term.slug,
            term.label,
            term.description,
        ),
    }
    if uses_split(participant):
        scope, history, _ = generation_scope(db, participant, term)
        explanation_payload["interaction_history"] = history
        explanation_payload["learning_scope"] = scope
    if participant.group_condition == "proposed":
        explanation_payload.update(
            {
                "learning_stage": learning_stage,
                "learner_state": {
                    "current_status": state.current_status,
                    "primary_misconception": state.primary_misconception,
                    "teaching_strategy": None if is_sufficient else strategy_for(learning_misconception_type, diagnosed_status, participant.group_condition),
                    "recurrence_count": state.recurrence_count,
                },
                "learning_misconception_type": learning_misconception_type,
                "misconception_teaching_guidance": _misconception_teaching_guidance(learning_misconception_type),
                "misconception_taxonomy": taxonomy_for_prompt(),
                "session_misconception_history": session_misconception_history(db, session.id),
            }
        )
    if is_sufficient:
        explanation_result = await _ai_call(db, "generate_correct_answer_summary", explanation_payload)
        feedback_text = explanation_result.get("summary") or ""
    else:
        explanation_result = await _ai_call(db, "explain_selected_distractor", explanation_payload)
        feedback_text = explanation_result.get("feedback") or ""
    if not feedback_text.strip():
        raise RuntimeError("AI explanation response was empty")

    grading_json["feedback_glossary"] = glossary_snapshot(feedback_text)
    turn.learner_response = response
    displayed_answer_options = (turn.practice_question_json or {}).get("options") or []
    # Resolve each displayed ID using the same snapshot mapping as grading.
    # Randomized IDs are participant-facing and differ from the source IDs.
    answer_key = {
        option["option_id"]: bool(
            _selected_learning_options(spec, [option["option_id"]], displayed_answer_options)[0].get("is_correct")
        )
        for option in displayed_answer_options
    }
    turn.question_shown_at = _naive_datetime(payload.get("question_shown_at"))
    turn.answered_at = _naive_datetime(payload.get("answered_at"))
    turn.response_time_sec = payload.get("response_time_sec")
    turn.ai_feedback = feedback_text
    turn.grading_json = grading_json
    state.stable_correct_count += 1 if is_sufficient else 0
    state.current_status = "stable_correct" if is_sufficient else diagnosed_status
    state.primary_misconception = None if is_sufficient else learning_misconception_type
    state.updated_reason = result["state_update_reason"]
    state.last_tutor_turn_id = turn.id
    next_url: str | None = None
    if session_completed:
        session.ended_at = now()
        assignment = db.query(TermAssignment).filter_by(participant_id=participant.id, term_id=session.term_id).one_or_none()
        if (is_sufficient or uses_split(participant)) and assignment and assignment.is_learning_target:
            assignment.is_learning_target = False
            assignment.priority_score = 0
            assignment.selection_reason = "学習セッション完了"
        db.flush()
        current_target_index = next(
            (index for index, target in enumerate(target_rows_before_completion) if target["term_slug"] == term.slug),
            -1,
        )
        if current_target_index >= 0:
            # Use the pre-completion order: a successful current term is
            # removed from learning_targets() before the next URL is chosen.
            remaining_targets = target_rows_before_completion[current_target_index + 1:]
        else:
            term_order = _test_term_order(participant)
            current_order = term_order.get(term.slug, -1)
            remaining_targets = [
                target
                for target in target_rows_before_completion
                if term_order.get(target["term_slug"], -1) > current_order
            ]
        if remaining_targets:
            participant.current_step = "learning_targets"
            next_url = f"/learning/{remaining_targets[0]['term_slug']}"
        else:
            participant.current_step = "retest"
            next_url = "/retest"
    _commit(db)
    return {
        "feedback": turn.ai_feedback,
        "answer_key": answer_key,
        "glossary": public_glossary(grading_json["feedback_glossary"]),
        "next_action": next_action,
        "is_sufficient": is_sufficient,
        "session_completed": session_completed,
        "learning_stage": learning_stage,
        "stage_completed": stage_completed,
        "next_learning_stage": next_learning_stage,
        "learning_misconception_type": learning_misconception_type,
        "learning_misconception_confidence": learning_misconception_confidence,
        "learning_misconception_reason": learning_misconception_reason,
        "turn_index": turn.turn_index,
        "max_turns": MAX_LEARNING_CONFIRMATION_ATTEMPTS,
        "attempts_used": attempts_used,
        "remaining_attempts": 0,
        "session_ended_by_attempt_limit": attempt_limit_reached,
        "next_url": next_url,
    }

async def score_phase(db: Session, participant_id: str, phase: str) -> dict[str, Any]:
    participant = get_participant(db, participant_id, for_update=True)
    _assert_participant_active(participant)
    if phase not in {"retest", "final_test"}:
        raise HTTPException(status_code=400, detail="unsupported score phase")
    _assert_phase_available(participant, phase)
    expected_variant = _expected_test_variant(db, participant, phase)
    attempts = db.query(Attempt).filter_by(participant_id=participant.id, phase=phase, is_correct=None).all()
    if not attempts:
        raise HTTPException(status_code=400, detail=f"{phase} attempts not found")
    if uses_split(participant):
        questions = split_questions_for_attempts(db, attempts)
        term_ids = {question.term_id for question in questions.values()}
        if db.query(Term.id).filter(Term.id.in_(term_ids)).count() != len(term_ids):
            raise HTTPException(status_code=503, detail={
                "error_code": "question_term_unavailable",
                "message": "問題に対応する用語データが見つかりません。管理者に連絡してください。",
            })
    if pending_question_review(db, participant.id, phase) is not None:
        raise HTTPException(status_code=409, detail="用語ごとの答え合わせを確認してから進んでください。")
    if uses_split(participant):
        expected_ids = {q["question_id"] for q in question_payloads(db, participant.id, phase)}
        if len(expected_ids) != len(_active_test_terms(db, participant)) * len(question_numbers(participant)) or {a.question_id for a in attempts} != expected_ids or len(attempts) != len(expected_ids):
            raise HTTPException(status_code=400, detail="今回の設問すべてに回答してください。")
    for attempt in attempts:
        question = db.get(Question, attempt.question_id)
        if not question or ("multi_select" not in question.question_type and question.question_type != "split_single"):
            raise HTTPException(status_code=400, detail="unsupported question type")
        term = db.get(Term, question.term_id)
        if term is None:
            raise HTTPException(
                status_code=503,
                detail={
                    "error_code": "question_term_unavailable",
                    "message": "問題に対応する用語データが見つかりません。管理者に連絡してください。",
                },
            )
        valid_variants = {f"{expected_variant}_q{number}" for number in question_numbers(participant)} if uses_split(participant) else {expected_variant}
        if not question.is_active or question.variant_key not in valid_variants or question.construct_key != assessment_construct_key(
            term.slug, phase, bank_version=assessment_bank_for_participant(participant)
        ):
            raise HTTPException(status_code=409, detail="この問題は今回のテスト対象ではありません。")
        result = _fixed_attempt_result(_selected_options(db, attempt))
        attempt.is_correct = result["is_correct"]
        attempt.score = result["score"]
        attempt.diagnosed_status = result["diagnosed_status"]
        attempt.misconception_type = result["misconception_type"]
        state = db.query(LearnerState).filter_by(participant_id=participant.id, term_id=attempt.term_id).one_or_none()
        if state is None:
            continue
        if phase == "retest":
            previous_query = db.query(Attempt).filter_by(participant_id=participant.id, term_id=attempt.term_id, phase="pretest")
            if uses_split(participant):
                previous_query = previous_query.join(Question, Question.id == Attempt.question_id).filter(Question.variant_key == f"pretest_v1_q{parse_split_variant(question.variant_key)[1]}")
            previous = previous_query.order_by(Attempt.created_at.desc()).first()
            if previous and previous.misconception_type in {"M1", "M3"} and previous.misconception_type == attempt.misconception_type:
                attempt.recurrence_flag = True
                state.recurrence_count += 1
                db.add(RecurrenceEvent(participant_id=participant.id, term_id=attempt.term_id, previous_attempt_id=previous.id, current_attempt_id=attempt.id, previous_misconception_type=previous.misconception_type, current_misconception_type=attempt.misconception_type, is_same_type=True, phase=phase))
        state.current_status = result["diagnosed_status"]
        state.primary_misconception = result["misconception_type"]
        state.teaching_strategy = ("general_explanation" if participant.group_condition == "control" else None) if attempt.is_correct else strategy_for(attempt.misconception_type, attempt.diagnosed_status, participant.group_condition)
        state.last_attempt_id = attempt.id
    db.flush()
    learning_target_slugs = _reset_test_learning_targets(db, participant, attempts)
    achieved_mastery = _is_mastery_test_batch(db, attempts)
    if phase == "retest":
        participant.retest_cycles_completed = (participant.retest_cycles_completed or 0) + 1
    four_topic_mode = participant_test_content_mode(participant) == FOUR_TOPIC_FUNDAMENTALS
    tests_completed = post_pretest_tests_completed(db, participant)
    retest_limit_reached = (
        not achieved_mastery
        and tests_completed >= MAX_POST_PRETEST_TESTS
    )
    if achieved_mastery or retest_limit_reached:
        participant.current_step = "survey"
        next_url = _next_url(participant.current_step)
    else:
        if (
            four_topic_mode
            and phase == "retest"
            and tests_completed < MAX_POST_PRETEST_TESTS
            and not learning_target_slugs
        ):
            learning_target_slugs = _set_four_topic_learning_targets(db, participant)
        participant.current_step = "learning_targets"
        next_url = f"/learning/{learning_target_slugs[0]}" if learning_target_slugs else _next_url(participant.current_step)
    _commit(db)
    return {
        "status": "completed",
        "next_step": participant.current_step,
        "next_url": next_url,
        "learning_target_slugs": learning_target_slugs,
        "retest_cycles_completed": participant.retest_cycles_completed,
        **post_pretest_test_progress(db, participant),
        "retest_cycle_limit_reached": retest_limit_reached,
    }


def _next_url(step: str) -> str:
    return {
        "presurvey": "/presurvey",
        "pretest": "/pretest",
        "learning_targets": "/learning-targets",
        "retest": "/retest",
        "final_test": "/final-test",
        "survey": "/survey",
        "finish": "/finish",
    }.get(step, "/start")


def _rate(items: list[Attempt], predicate) -> float | None:
    graded_items = [item for item in items if item.is_correct is not None]
    if not graded_items:
        return None
    return sum(1 for item in graded_items if predicate(item)) / len(graded_items)


def _active_test_terms(db: Session, participant: Participant) -> list[Term]:
    return (
        db.query(Term)
        .filter(Term.slug.in_(_test_term_slugs(participant)), Term.is_active.is_(True))
        .order_by(Term.display_order)
        .all()
    )


def _is_mastery_test_batch(db: Session, attempts: list[Attempt]) -> bool:
    participant = db.get(Participant, attempts[0].participant_id) if attempts else None
    active_term_ids = {term.id for term in _active_test_terms(db, participant)} if participant else set()
    split = bool(participant and uses_split(participant))
    return (
        bool(active_term_ids)
        and len(attempts) == len(active_term_ids) * (len(question_numbers(participant)) if split else 1)
        and {attempt.term_id for attempt in attempts} == active_term_ids
        and (not split or set(split_item_keys(db, attempts).values()) == {(term_id, number) for term_id in active_term_ids for number in question_numbers(participant)})
        and all(attempt.is_correct is True for attempt in attempts)
    )


def _reset_test_learning_targets(db: Session, participant: Participant, attempts: list[Attempt]) -> list[str]:
    # A retest/final-test result starts a new learning-round decision.  Any
    # material prepared for the previous round is tied to stale learner state
    # and must not leak into the new round.
    discard_unconsumed_prefetches(db, participant.id, reason="new_learning_round")
    active_terms = _active_test_terms(db, participant)
    active_term_ids = {term.id for term in active_terms}
    attempts_by_term: dict[str, list[Attempt]] = {term_id: [] for term_id in active_term_ids}
    for attempt in attempts:
        if attempt.term_id in attempts_by_term:
            attempts_by_term[attempt.term_id].append(attempt)

    assignments = {
        assignment.term_id: assignment
        for assignment in db.query(TermAssignment).filter_by(participant_id=participant.id).all()
    }
    for term in active_terms:
        assignment = assignments.get(term.id)
        if not assignment:
            assignment = TermAssignment(
                participant_id=participant.id,
                term_id=term.id,
                group_condition=participant.group_condition,
            )
            db.add(assignment)
            assignments[term.id] = assignment

        term_attempts = attempts_by_term[term.id]
        if uses_split(participant):
            state = db.query(LearnerState).filter_by(participant_id=participant.id, term_id=term.id).one_or_none()
            kind = primary_type([a.misconception_type for a in term_attempts if not a.is_correct])
            if state:
                state.primary_misconception = kind
                state.current_status = "stable_correct" if kind is None else ("unknown" if kind == "unknown" else "misconception")
                state.teaching_strategy = strategy_for(kind, state.current_status, participant.group_condition) if kind else None
            assignment.is_learning_target = any(not a.is_correct for a in term_attempts)
            assignment.priority_score = 60 if assignment.is_learning_target else 0
            assignment.selection_reason = "直前のテストの不正解設問を学習" if assignment.is_learning_target else "正解したため除外"
            continue
        failed_attempt = next((attempt for attempt in term_attempts if attempt.is_correct is not True), None)
        if len(term_attempts) == 1 and failed_attempt is None:
            assignment.is_learning_target = False
            assignment.priority_score = 0
            assignment.selection_reason = "正解したため次周回から除外"
        elif failed_attempt:
            assignment.is_learning_target = True
            assignment.priority_score, assignment.selection_reason = _priority(failed_attempt)
        else:
            assignment.is_learning_target = True
            assignment.priority_score = 60
            assignment.selection_reason = "再テストの確認が不完全なため学習"

    db.flush()
    return [row["term_slug"] for row in learning_targets(db, participant.id)]


def _set_four_topic_learning_targets(db: Session, participant: Participant) -> list[str]:
    """Schedule the standard learning round when a four-topic test is perfect."""
    if participant_test_content_mode(participant) != FOUR_TOPIC_FUNDAMENTALS:
        return []

    active_terms = _active_test_terms(db, participant)
    states = {
        state.term_id
        for state in db.query(LearnerState)
        .filter(LearnerState.participant_id == participant.id)
        .all()
    }
    if {term.id for term in active_terms} - states:
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": "learning_navigation_unavailable",
                "message": "学習対象と進行状態に不整合があります。管理者に連絡してください。",
            },
        )

    assignments = {
        row.term_id: row
        for row in db.query(TermAssignment)
        .filter_by(participant_id=participant.id)
        .all()
    }
    for assignment in assignments.values():
        assignment.is_learning_target = False

    for term in active_terms:
        assignment = assignments.get(term.id)
        if assignment is None:
            assignment = TermAssignment(
                participant_id=participant.id,
                term_id=term.id,
                group_condition=participant.group_condition,
            )
            db.add(assignment)
        assignment.is_learning_target = True
        assignment.priority_score = 0
        assignment.selection_reason = "4用語版の固定学習周回"

    db.flush()
    targets = learning_targets(db, participant.id)
    target_slugs = [row["term_slug"] for row in targets]
    expected_slugs = {term.slug for term in active_terms}
    if len(target_slugs) != len(expected_slugs) or set(target_slugs) != expected_slugs:
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": "learning_navigation_unavailable",
                "message": "学習対象と進行状態に不整合があります。管理者に連絡してください。",
            },
        )
    return [term.slug for term in active_terms]


def _latest_retest_mastery_attempts(db: Session, attempts: list[Attempt]) -> list[Attempt]:
    if attempts and uses_split(db.get(Participant, attempts[0].participant_id)):
        rounds = {}
        for attempt in attempts:
            rounds.setdefault(_attempt_test_round(attempt), []).append(attempt)
        latest = max(rounds.values(), key=lambda items: max(a.created_at for a in items))
        return latest if _is_mastery_test_batch(db, latest) else []
    participant = db.get(Participant, attempts[0].participant_id) if attempts else None
    active_terms = _active_test_terms(db, participant) if participant else []
    active_term_ids = {term.id for term in active_terms}
    latest_by_term: dict[str, Attempt] = {}
    for attempt in sorted(attempts, key=lambda item: (item.created_at, item.answered_at or item.created_at, item.id), reverse=True):
        if attempt.term_id in active_term_ids:
            latest_by_term.setdefault(attempt.term_id, attempt)
    if set(latest_by_term) != active_term_ids or not all(latest_by_term[term_id].is_correct is True for term_id in active_term_ids):
        return []
    return [latest_by_term[term.id] for term in active_terms]


def _round_number(test_round: str | None) -> int | None:
    match = re.fullmatch(r"retest_(\d+)", test_round or "")
    return int(match.group(1)) if match else None


def _round_label(phase: str, attempt_index: int) -> str:
    if phase == "pretest":
        return "test"
    if phase == "retest":
        return f"retest_{attempt_index}"
    if phase == "final_test":
        return "retest_1"
    return phase


def _attempt_test_round(attempt: Attempt) -> str:
    return attempt.test_round or _round_label(attempt.phase, attempt.attempt_index)


def _round_sort_key(test_round: str, phase: str, attempt_index: int) -> tuple[int, int, int]:
    if test_round == "test":
        return (0, 0, attempt_index)
    number = _round_number(test_round)
    if number is not None:
        return (1, number, attempt_index)
    phase_order = {}
    return (2, phase_order.get(phase, 99), attempt_index)


def _attempt_sort_key(attempt: Attempt) -> tuple[int, int, int, str]:
    return (*_round_sort_key(_attempt_test_round(attempt), attempt.phase, attempt.attempt_index), attempt.created_at.isoformat())


def _test_rounds(attempts: list[Attempt], *, split: bool = False) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, int], list[Attempt]] = {}
    for attempt in attempts:
        if attempt.phase not in TEST_PHASES:
            continue
        grouped.setdefault((_attempt_test_round(attempt), attempt.phase, attempt.attempt_index), []).append(attempt)

    rows: list[dict[str, Any]] = []
    pretest_score: float | None = None
    previous_score: float | None = None
    for test_round, phase, attempt_index in sorted(grouped, key=lambda item: _round_sort_key(item[0], item[1], item[2])):
        items = grouped[(test_round, phase, attempt_index)]
        score_rate = _rate(items, lambda attempt: bool(attempt.is_correct))
        if phase == "pretest" and attempt_index == 1:
            pretest_score = score_rate
        incorrect_count = sum(1 for attempt in items if attempt.is_correct is False)
        row = {
            "round": test_round,
            "phase": phase,
            "attempt_index": attempt_index,
            "question_count": len(items),
            "correct_count": sum(1 for attempt in items if attempt.is_correct is True),
            "score_rate": score_rate,
            "score_delta_from_pretest_pt": None if score_rate is None or pretest_score is None else round((score_rate - pretest_score) * 100, 6),
            "score_delta_from_previous_test_pt": None if score_rate is None or previous_score is None else round((score_rate - previous_score) * 100, 6),
            "remaining_learning_target_count": len({a.term_id for a in items if a.is_correct is False}) if phase in {"pretest", "retest", "final_test"} else None,
            "scoring_unit": "subquestion" if split else "term",
            "event_time": _iso(max((attempt.answered_at or attempt.created_at for attempt in items), default=None)),
        }
        rows.append(row)
        if score_rate is not None:
            previous_score = score_rate
    return rows


def _misconception_value(attempt: Attempt) -> str | None:
    if attempt.is_correct:
        return None
    return attempt.misconception_type or attempt.diagnosed_status


def _misconception_change_type(initial: Attempt | None, latest: Attempt | None) -> str | None:
    if not initial or not latest:
        return None
    if latest.phase == "pretest":
        return None
    initial_m = _misconception_value(initial)
    latest_m = _misconception_value(latest)
    if initial.is_correct and latest.is_correct:
        return None
    if initial.is_correct and latest.is_correct is False:
        return "regressed"
    if not initial.is_correct and latest.is_correct:
        return "resolved"
    if initial_m == "unknown" and latest_m == "unknown":
        return "unknown_persisted"
    if initial_m in {"M1", "M3"} and latest_m == initial_m:
        return "same_type_recurred"
    if initial_m in {"M1", "M3"} and latest_m in {"M1", "M3"} and latest_m != initial_m:
        return "changed_type"
    return None


def _misconception_timeline(attempts: list[Attempt], terms: dict[str, Term]) -> dict[str, Any]:
    by_term: dict[str, list[Attempt]] = {}
    for attempt in attempts:
        if attempt.phase in TEST_PHASES:
            by_term.setdefault(attempt.term_id, []).append(attempt)

    terms_out: list[dict[str, Any]] = []
    for term_id, items in sorted(by_term.items(), key=lambda pair: terms.get(pair[0]).display_order if terms.get(pair[0]) else 99):
        ordered = sorted(items, key=_attempt_sort_key)
        initial = next((attempt for attempt in ordered if attempt.phase == "pretest"), ordered[0] if ordered else None)
        latest = ordered[-1] if ordered else None
        term = terms.get(term_id)
        terms_out.append(
            {
                "term_slug": term.slug if term else None,
                "term_label": term.label if term else None,
                "change_type": _misconception_change_type(initial, latest),
                "events": [
                    {
                        "round": _attempt_test_round(attempt),
                        "phase": attempt.phase,
                        "attempt_index": attempt.attempt_index,
                        "is_correct": attempt.is_correct,
                        "misconception_type": _misconception_value(attempt),
                        "diagnosed_status": attempt.diagnosed_status,
                        "recurrence_flag": attempt.recurrence_flag,
                        "event_time": _iso(attempt.answered_at or attempt.created_at),
                    }
                    for attempt in ordered
                ],
            }
        )
    return {"terms": terms_out}


def _learning_burden(db: Session, participant_id: str, attempts: list[Attempt]) -> dict[str, Any]:
    all_sessions = db.query(TutorSession).filter_by(participant_id=participant_id).all()
    session_ids = [session.id for session in all_sessions]
    all_turns = db.query(TutorTurn).filter(TutorTurn.tutor_session_id.in_(session_ids or ["__none__"])).all()
    turns_by_session: dict[str, list[TutorTurn]] = {}
    for turn in all_turns:
        turns_by_session.setdefault(turn.tutor_session_id, []).append(turn)

    def counts_as_learning(session: TutorSession) -> bool:
        state = _prefetch_state(session)
        if state not in PREFETCH_STATES:
            return True
        if state not in {"pending", "generating", "ready", "failed", "discarded"}:
            return True
        # A failed/discarded prefetch can still become a real interactive
        # session through synchronous fallback.  An untouched prefetched v1
        # has no answer and contributes neither burden nor answer history.
        for turn in turns_by_session.get(session.id, []):
            diagnosis = turn.diagnosis_json or {}
            if turn.learner_response is not None or turn.grading_json or diagnosis.get("generation_origin") != "prefetch":
                return True
        return False

    sessions = [session for session in all_sessions if counts_as_learning(session)]
    actual_session_ids = {session.id for session in sessions}
    turns = [turn for turn in all_turns if turn.tutor_session_id in actual_session_ids]
    retest_count = max(
        (_round_number(_attempt_test_round(attempt)) or 0 for attempt in attempts if attempt.phase in {"retest", "final_test"}),
        default=0,
    )
    legacy_test_time = 0.0
    term_page_times: dict[str, float] = {}
    for attempt in attempts:
        if attempt.phase not in TEST_PHASES:
            continue
        timing = attempt.test_page_timing_json
        if (
            isinstance(timing, dict)
            and timing.get("measurement_version") == "term_page_v1"
            and timing.get("page_id")
            and isinstance(timing.get("elapsed_time_sec"), (int, float))
        ):
            term_page_times.setdefault(str(timing["page_id"]), float(timing["elapsed_time_sec"]))
        else:
            legacy_test_time += attempt.response_time_sec or 0
    test_time = legacy_test_time + sum(term_page_times.values())
    learning_time = sum(turn.response_time_sec or 0 for turn in turns)
    retained_count = sum(1 for attempt in attempts if attempt.phase in {"pretest", "retest"} and attempt.is_correct is False)
    return {
        "retest_count": retest_count,
        "tutor_session_count": len(sessions),
        "tutor_turn_count": len(turns),
        "learning_target_retained_count": retained_count,
        "total_learning_time_sec": learning_time,
        "total_test_time_sec": test_time,
    }


def _condition_check(db: Session, participant: Participant, attempts: list[Attempt]) -> dict[str, Any]:
    sessions = db.query(TutorSession).filter_by(participant_id=participant.id).all()
    session_ids = [session.id for session in sessions]
    turns = db.query(TutorTurn).filter(TutorTurn.tutor_session_id.in_(session_ids or ["__none__"])).all()
    strategies = [turn.teaching_strategy for turn in turns if turn.teaching_strategy]
    return {
        "control_general_explanation_maintained": all(strategy == "general_explanation" for strategy in strategies) if participant.group_condition == "control" else None,
        "proposed_adaptive_strategy_used": any(strategy != "general_explanation" for strategy in strategies) if participant.group_condition == "proposed" else None,
    }


def recalculate_evaluation(db: Session, participant_id: str) -> EvaluationSummary:
    participant = get_participant(db, participant_id)
    assert_current_experiment(participant)
    attempts = db.query(Attempt).filter_by(participant_id=participant.id).all()
    by_phase = {phase: [a for a in attempts if a.phase == phase] for phase in TEST_PHASES}
    final_items = by_phase["final_test"]
    final_score_source = "final_test" if final_items else None
    retest_mastery_items = _latest_retest_mastery_attempts(db, by_phase["retest"])
    final_test_skipped = False
    if not final_items and retest_mastery_items:
        final_items = retest_mastery_items
        final_score_source = "retest_mastery"
        final_test_skipped = True
    initial_m = [a for a in by_phase["pretest"] if a.misconception_type in {"M1", "M3"}]
    metrics = participant_metrics(db, participant)
    split_keys = split_item_keys(db, [a for a in attempts if a.phase in TEST_PHASES]) if uses_split(participant) else {}
    def m_rate(m: str) -> float | None:
        denom = [a for a in initial_m if a.misconception_type == m]
        if not denom:
            return None
        if uses_split(participant):
            initial_by_key = {split_keys[a.question_id] for a in denom}
            paired = [a for a in attempts if _attempt_test_round(a) == "retest_1" and a.is_correct is not None]
            if len(paired) != len(_active_test_terms(db, participant)) * len(question_numbers(participant)):
                return None
            return sum(a.misconception_type == m for a in paired if split_keys[a.question_id] in initial_by_key) / len(denom)
        rec_terms = {a.term_id for a in by_phase["retest"] if a.recurrence_flag and a.misconception_type == m}
        return len(rec_terms) / len(denom)

    def final_score_value(attempt: Attempt) -> bool:
        return bool(attempt.is_correct)

    condition_check = _condition_check(db, participant, attempts)
    condition_check.update(
        {
            "final_test_skipped_after_retest_mastery": final_test_skipped,
            "final_score_source": final_score_source,
        }
    )
    summary = EvaluationSummary(
        participant_id=participant.id,
        group_condition=participant.group_condition,
        pretest_score=_rate(by_phase["pretest"], lambda a: bool(a.is_correct)),
        retest_score=_rate(by_phase["retest"], lambda a: bool(a.is_correct)),
        attainment_correct_rate=_rate(final_items, final_score_value),
        same_misconception_recurrence_rate=metrics["h2"]["value"],
        m1_recurrence_rate=m_rate("M1"),
        m3_recurrence_rate=m_rate("M3"),
        learning_target_count=db.query(func.count(TermAssignment.id)).filter_by(participant_id=participant.id, is_learning_target=True).scalar() or 0,
        score_timeline_json={
            "rounds": _test_rounds(attempts, split=uses_split(participant)),
            "final_test_skipped_after_retest_mastery": final_test_skipped,
            "final_score_source": final_score_source,
        },
        misconception_timeline_json=_misconception_timeline(attempts, _term_map(db)),
        learning_burden_json=_learning_burden(db, participant.id, attempts),
        condition_check_json=condition_check,
        hypothesis_metrics_json=metrics,
        completed=participant.completed_at is not None and participant.completion_reason != "give_up",
    )
    db.add(summary)
    _commit(db)
    db.refresh(summary)
    return summary


def _has_scored_pretest(db: Session, participant_id: str) -> bool:
    participant = get_participant(db, participant_id)
    active_term_ids = {term.id for term in _active_test_terms(db, participant)}
    if not active_term_ids:
        return False
    attempts = db.query(Attempt).filter_by(participant_id=participant_id, phase="pretest").all()
    attempts_by_term: dict[str, list[Attempt]] = {term_id: [] for term_id in active_term_ids}
    for attempt in attempts:
        if attempt.term_id in attempts_by_term:
            attempts_by_term[attempt.term_id].append(attempt)
    return bool(attempts_by_term) and all(
        term_attempts and all(attempt.is_correct is not None for attempt in term_attempts)
        for term_attempts in attempts_by_term.values()
    )


def _latest_evaluation_source_at(db: Session, participant: Participant) -> datetime | None:
    timestamps = [participant.updated_at]
    source_queries = [
        (Attempt, Attempt.updated_at),
        (LearnerState, LearnerState.updated_at),
        (TermAssignment, TermAssignment.created_at),
        (RecurrenceEvent, RecurrenceEvent.created_at),
        (TutorSession, TutorSession.created_at),
        (ParticipantSurvey, ParticipantSurvey.created_at),
    ]
    for model, timestamp_column in source_queries:
        value = db.query(func.max(timestamp_column)).filter(model.participant_id == participant.id).scalar()
        if value:
            timestamps.append(value)

    turn_value = (
        db.query(func.max(TutorTurn.updated_at))
        .join(TutorSession, TutorTurn.tutor_session_id == TutorSession.id)
        .filter(TutorSession.participant_id == participant.id)
        .scalar()
    )
    if turn_value:
        timestamps.append(turn_value)
    return max(timestamps) if timestamps else None


def _ensure_evaluation_summary(db: Session, participant: Participant) -> EvaluationSummary | None:
    latest = (
        db.query(EvaluationSummary)
        .filter_by(participant_id=participant.id)
        .order_by(EvaluationSummary.created_at.desc(), EvaluationSummary.id.desc())
        .first()
    )
    if not metrics_eligible(participant) or not _has_scored_pretest(db, participant.id):
        return latest
    source_at = _latest_evaluation_source_at(db, participant)
    expected_completed = participant.completed_at is not None and participant.completion_reason != "give_up"
    legacy_analytics_only = not can_resume(participant)
    summary_is_stale = (
        latest is None
        or (latest.hypothesis_metrics_json or {}).get("metrics_version") != METRICS_VERSION
        or (source_at is not None and latest.created_at < source_at)
    )
    if (
        summary_is_stale
        or (not legacy_analytics_only and latest.completed != expected_completed)
    ):
        if can_resume(participant):
            return recalculate_evaluation(db, participant.id)
        metrics = participant_metrics(db, participant)
        copied_fields = (
            "pretest_score", "retest_score", "attainment_correct_rate",
            "legacy_transfer_correct_rate", "same_misconception_recurrence_rate",
            "m1_recurrence_rate", "legacy_m2_recurrence_rate", "m3_recurrence_rate",
            "legacy_m4_failure_rate", "legacy_unknown_persistence_rate", "learning_target_count",
            "score_timeline_json", "misconception_timeline_json", "learning_burden_json",
            "condition_check_json", "completed",
        )
        summary = EvaluationSummary(
            participant_id=participant.id,
            group_condition=participant.group_condition,
            **({field: getattr(latest, field) for field in copied_fields} if latest else {
                "learning_target_count": 0,
                "completed": False,
            }),
            hypothesis_metrics_json=metrics,
        )
        db.add(summary)
        _commit(db)
        db.refresh(summary)
        return summary
    return latest


MISCONCEPTION_TRANSITION_TYPES = (
    "resolved",
    "same_type_recurred",
    "changed_type",
    "unknown_persisted",
    "regressed",
    "unclassified",
)


def _group_misconception_transition_summary(
    group_participants: list[Participant],
    latest_summaries: list[EvaluationSummary],
    terms: dict[str, Term],
    mode: str,
) -> dict[str, Any]:
    summaries_by_participant = {summary.participant_id: summary for summary in latest_summaries}
    mode_slugs = set(FOUR_TOPIC_TERM_SLUGS) if mode == "four_topic_fundamentals" else PRETEST_TERM_SLUGS
    active_terms = sorted(
        (term for term in terms.values() if term.slug in mode_slugs),
        key=lambda term: term.display_order,
    )
    output_terms: list[dict[str, Any]] = []

    for term in active_terms:
        counts = {transition_type: 0 for transition_type in MISCONCEPTION_TRANSITION_TYPES}
        eligible_count = 0
        for participant in group_participants:
            summary = summaries_by_participant.get(participant.id)
            timeline_terms = (summary.misconception_timeline_json or {}).get("terms", []) if summary else []
            term_timeline = next((row for row in timeline_terms if row.get("term_slug") == term.slug), None)
            events = (term_timeline or {}).get("events", [])
            if not any(event.get("phase") == "pretest" for event in events):
                continue
            eligible_count += 1
            change_type = (term_timeline or {}).get("change_type") or "unclassified"
            if change_type not in counts:
                change_type = "unclassified"
            counts[change_type] += 1

        rates = {
            transition_type: counts[transition_type] / eligible_count if eligible_count else 0
            for transition_type in MISCONCEPTION_TRANSITION_TYPES
        }
        output_terms.append(
            {
                "term_slug": term.slug,
                "term_label": term.label,
                "eligible_count": eligible_count,
                "missing_count": max(len(group_participants) - eligible_count, 0),
                "counts": counts,
                "rates": rates,
            }
        )

    return {"terms": output_terms}


def admin_summary(db: Session) -> dict[str, Any]:
    participants = [
        participant for participant in db.query(Participant).filter_by(consent_checked=True).all()
        if can_resume(participant)
    ]
    terms = _term_map(db)
    rows = []
    cohorts = {
        (
            first_question_enabled(participant),
            participant_test_content_mode(participant),
            participant.experiment_spec_version,
            participant.protocol_id,
        )
        for participant in participants
    } or {(True, "four_topic_fundamentals", CURRENT_EXPERIMENT_SPEC_VERSION, CURRENT_PROTOCOL_ID)}
    for condition, mode, spec_version, protocol_id in sorted(cohorts):
        for group in ("control", "proposed"):
            group_participants = [
                p for p in participants
                if p.group_condition == group
                and first_question_enabled(p) == condition
                and participant_test_content_mode(p) == mode
                and p.experiment_spec_version == spec_version
                and p.protocol_id == protocol_id
            ]
            latest_summaries = []
            for p in group_participants:
                summary = (
                    _ensure_evaluation_summary(db, p)
                    if is_current_registration(p) or (spec_version, protocol_id) == SPEC67_FOUR_TOPIC_V4_PROTOCOL
                    else db.get(EvaluationSummary, p.id)
                )
                if summary:
                    latest_summaries.append(summary)

            def avg(attr: str):
                vals = [getattr(summary, attr) for summary in latest_summaries if getattr(summary, attr) is not None]
                return sum(vals) / len(vals) if vals else None

            def avg_final_delta() -> float | None:
                vals = []
                for summary in latest_summaries:
                    rounds = (summary.score_timeline_json or {}).get("rounds") or []
                    final_round = next((row for row in reversed(rounds) if row.get("phase") == "final_test"), None)
                    if final_round and final_round.get("score_delta_from_pretest_pt") is not None:
                        vals.append(final_round["score_delta_from_pretest_pt"])
                    elif (summary.score_timeline_json or {}).get("final_score_source") == "retest_mastery" and summary.pretest_score is not None and summary.attainment_correct_rate is not None:
                        vals.append(round((summary.attainment_correct_rate - summary.pretest_score) * 100, 6))
                return sum(vals) / len(vals) if vals else None

            rows.append(
                {
                    "group_condition": group,
                    "experiment_spec_version": spec_version,
                    "protocol_id": protocol_id,
                    "test_content_mode": mode,
                    "test_content_mode_label": test_content_mode_label(mode),
                    "participant_count": len(group_participants),
                    "first_question_only": condition,
                    "same_misconception_recurrence_rate": avg("same_misconception_recurrence_rate"),
                    "attainment_correct_rate": avg("attainment_correct_rate"),
                    "avg_score_delta_from_pretest_pt": avg_final_delta(),
                    "misconception_transition_summary": _group_misconception_transition_summary(group_participants, latest_summaries, terms, mode),
                }
            )
    hypothesis_rows = current_metrics(db)
    for metric_row in hypothesis_rows:
        if metric_row["experiment_spec_version"] == 52:
            _ensure_evaluation_summary(db, get_participant(db, metric_row["participant_id"]))
    return {"groups": rows, "hypotheses": group_metrics(hypothesis_rows)}


EXPORTS = {
    "participants": (Participant, ["id", "participant_code", "display_code", "group_condition", "assignment_method", "test_content_mode", "show_pretest_results", "show_retest_results", "show_question_reviews", "first_question_only", "learning_material_glossary_mode", "test_page_mode", "current_step", "started_at", "completed_at", "completion_reason"]),
    "attempts": (Attempt, ["id", "participant_id", "participant_code", "term_id", "phase", "test_round", "question_id", "legacy_selected_option_id", "selected_option_ids", "legacy_reason_text", "legacy_free_text_answer", "response_time_sec", "test_page_timing_json", "question_shown_at", "answered_at", "question_body_snapshot", "option_order_snapshot", "question_review_acknowledged_at", "is_correct", "score", "diagnosed_status", "misconception_type", "recurrence_flag", "legacy_l0_success", "legacy_requires_manual_review", "created_at"]),
    "learner_states": (LearnerState, ["participant_id", "participant_code", "term_id", "current_status", "primary_misconception", "legacy_scaffolding_level", "teaching_strategy", "stable_correct_count", "recurrence_count", "legacy_l0_success_count", "updated_at"]),
    "tutor_sessions": (TutorSession, ["id", "participant_id", "participant_code", "term_id", "session_index", "group_condition", "started_at", "ended_at", "prefetch_state", "prefetch_source_session_id", "prefetch_requested_at", "prefetch_generating_at", "prefetch_ready_at", "prefetch_consumed_at", "prefetch_failed_at", "prefetch_discarded_at", "prefetch_error_code"]),
    "tutor_turns": (TutorTurn, ["id", "tutor_session_id", "participant_id", "participant_code", "turn_index", "legacy_scaffolding_level", "teaching_strategy", "legacy_strategy_changed", "tutor_message", "diagnosis_json", "practice_question_json", "learner_response", "ai_feedback", "legacy_next_scaffolding_level", "legacy_forbidden_help_given", "question_shown_at", "answered_at", "response_time_sec", "created_at"]),
    "recurrence_events": (RecurrenceEvent, ["id", "participant_id", "participant_code", "term_id", "previous_attempt_id", "current_attempt_id", "previous_misconception_type", "current_misconception_type", "is_same_type", "phase", "created_at"]),
    "ai_call_logs": (AICallLog, ["id", "participant_id", "participant_code", "provider", "fallback_provider", "purpose", "request_payload", "response_payload", "status", "error_code", "error_message", "latency_ms", "created_at"]),
    "evaluation_summary": (EvaluationSummary, ["participant_id", "participant_code", "group_condition", "pretest_score", "retest_score", "attainment_correct_rate", "same_misconception_recurrence_rate", "m1_recurrence_rate", "legacy_m2_recurrence_rate", "m3_recurrence_rate", "learning_target_count", "score_timeline_json", "misconception_timeline_json", "learning_burden_json", "condition_check_json", "completed", "created_at"]),
    "participant_surveys": (ParticipantSurvey, ["id", "participant_id", "participant_code", "phase", "survey_version", "responses_json", "ai_experience_level", "programming_experience_level", "llm_usage_level", "self_rated_ai_knowledge", "term_confidences", "usability_rating", "helpfulness_rating", "perceived_hint_amount", "free_comment", "created_at"]),
}


def _iso(value: Any) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _term_map(db: Session) -> dict[str, Term]:
    return {term.id: term for term in db.query(Term).all()}


def _participant_map(db: Session) -> dict[str, Participant]:
    return {participant.id: participant for participant in db.query(Participant).all()}


def _option_map(db: Session) -> dict[str, QuestionOption]:
    return {option.id: option for option in db.query(QuestionOption).all()}


def _question_map(db: Session) -> dict[str, Question]:
    return {question.id: question for question in db.query(Question).all()}


def _stored_participant_code(participant: Participant | None) -> str | None:
    return participant_code_for_record(participant) if participant is not None else None


def _attempt_log_row(
    attempt: Attempt,
    participants: dict[str, Participant],
    terms: dict[str, Term],
    questions: dict[str, Question],
    options: dict[str, QuestionOption],
) -> dict[str, Any]:
    participant = participants.get(attempt.participant_id)
    term = terms.get(attempt.term_id)
    question = questions.get(attempt.question_id)
    selected_options = [options[option_id] for option_id in (attempt.selected_option_ids or []) if option_id in options]
    selected_option_body = _selected_option_label_text(selected_options)
    if selected_option_body is None and participant and not can_resume(participant):
        selected_option_body = legacy_selected_option_body(attempt, options)
    return {
        "attempt_id": attempt.id,
        "learning_material_glossary_mode": participant.learning_material_glossary_mode if participant else None,
        "test_content_mode": participant.test_content_mode if participant else None,
        "test_content_mode_label": test_content_mode_label(participant.test_content_mode) if participant else None,
        "test_page_mode": participant.test_page_mode if participant else None,
        "test_timing_unit": "term_page" if participant and effective_test_page_mode(participant) == "per_term" else "per_question",
        **({"legacy_fields": legacy_fields(attempt)} if participant and not can_resume(participant) else {}),
        "participant_id": attempt.participant_id,
        "participant_code": _stored_participant_code(participant),
        "display_code": participant.display_code if participant else None,
        "legacy_read_only": bool(participant and not can_resume(participant)),
        "group_condition": participant.group_condition if participant else None,
        "phase": attempt.phase,
        "test_round": _attempt_test_round(attempt),
        "term_slug": term.slug if term else None,
        "term_label": term.label if term else None,
        "question_body": attempt.question_body_snapshot or (question.body if question else None),
        "selected_option_body": selected_option_body,
        "selected_option_ids": attempt.selected_option_ids,
        "question_body_snapshot": attempt.question_body_snapshot,
        "option_order_snapshot": attempt.option_order_snapshot,
        "test_glossary": attempt.glossary_snapshot,
        "response_time_sec": attempt.response_time_sec,
        "response_time_unit": "term_page" if attempt.test_page_timing_json else "per_question",
        "test_page_timing_json": attempt.test_page_timing_json,
        "question_shown_at": _iso(attempt.question_shown_at),
        "answered_at": _iso(attempt.answered_at),
        "question_review_acknowledged_at": _iso(attempt.question_review_acknowledged_at),
        "is_correct": attempt.is_correct,
        "score": attempt.score,
        "diagnosed_status": attempt.diagnosed_status,
        "misconception_type": attempt.misconception_type,
        "recurrence_flag": attempt.recurrence_flag,
        "created_at": _iso(attempt.created_at),
    }


def _turn_log_row(turn: TutorTurn, session: TutorSession, participant: Participant | None, term: Term | None) -> dict[str, Any]:
    stage_meta = (turn.practice_question_json or {}).get("stage_meta") or {}
    grading = turn.grading_json or {}
    practice_question = turn.practice_question_json or {}
    diagnosis = turn.diagnosis_json or {}
    return {
        "tutor_turn_id": turn.id,
        **({"legacy_fields": legacy_fields(turn)} if participant and not can_resume(participant) else {}),
        "tutor_session_id": turn.tutor_session_id,
        "participant_id": session.participant_id,
        "participant_code": _stored_participant_code(participant),
        "display_code": participant.display_code if participant else None,
        "test_content_mode": participant.test_content_mode if participant else None,
        "test_content_mode_label": test_content_mode_label(participant.test_content_mode) if participant else None,
        "legacy_read_only": bool(participant and not can_resume(participant)),
        "group_condition": session.group_condition,
        "term_slug": term.slug if term else None,
        "term_label": term.label if term else None,
        "session_index": session.session_index,
        "turn_index": turn.turn_index,
        "learning_stage": stage_meta.get("learning_stage"),
        "learning_stage_label": stage_meta.get("learning_stage_label"),
        "component_term": stage_meta.get("component_term"),
        "next_learning_stage": grading.get("next_learning_stage"),
        "teaching_strategy": turn.teaching_strategy,
        "mandatory_elements": (turn.diagnosis_json or {}).get("mandatory_elements"),
        "mandatory_elements_validation": (turn.diagnosis_json or {}).get("mandatory_elements_validation"),
        "teaching_contract": (turn.diagnosis_json or {}).get("teaching_contract"),
        "teaching_contract_validation": (turn.diagnosis_json or {}).get("teaching_contract_validation"),
        "material_structure_validation": (turn.diagnosis_json or {}).get("material_structure_validation"),
        "taxonomy_version": (turn.diagnosis_json or {}).get("taxonomy_version"),
        "prompt_contract_version": (turn.diagnosis_json or {}).get("prompt_contract_version"),
        "learning_content_version": diagnosis.get("learning_content_version"),
        "generation_origin": diagnosis.get("generation_origin"),
        "prefetch_audit": diagnosis.get("prefetch"),
        "prefetch_state": _prefetch_state(session),
        "prefetch_source_session_id": session.prefetch_source_session_id,
        "tutor_message": turn.tutor_message,
        "material_glossary": diagnosis.get("material_glossary"),
        "learner_prompt": turn.learner_prompt,
        "question_body": practice_question.get("body"),
        "selected_option_body": grading.get("selected_option_body"),
        "learner_response": turn.learner_response,
        "is_sufficient": grading.get("is_sufficient"),
        "learning_misconception_type": grading.get("learning_misconception_type"),
        "ai_feedback": turn.ai_feedback,
        "feedback_glossary": grading.get("feedback_glossary"),
        "practice_question": practice_question,
        "grading_json": turn.grading_json,
        "response_time_sec": turn.response_time_sec if turn.response_time_sec is not None else grading.get("response_time_sec"),
        "question_shown_at": _iso(turn.question_shown_at),
        "material_viewed_at": _iso(turn.material_viewed_at),
        "answered_at": _iso(turn.answered_at),
        "created_at": _iso(turn.created_at),
    }


def _answer_event_time(row: dict[str, Any]) -> str:
    return row.get("answered_at") or row.get("created_at") or ""


def _answer_history_attempt_row(attempt_row: dict[str, Any]) -> dict[str, Any]:
    return {
        **attempt_row,
        "answer_log_id": f"attempt:{attempt_row['attempt_id']}",
        "source_type": "test_attempt",
        "source_id": attempt_row["attempt_id"],
        "learning_stage": None,
        "turn_index": None,
        "is_sufficient": None,
        "teaching_strategy": None,
        "learner_response": attempt_row.get("selected_option_body") or (attempt_row.get("legacy_fields") or {}).get("free_text_answer") or (attempt_row.get("legacy_fields") or {}).get("reason_text"),
    }


def _answer_history_turn_row(turn_row: dict[str, Any]) -> dict[str, Any]:
    return {
        **turn_row,
        "answer_log_id": f"tutor_turn:{turn_row['tutor_turn_id']}",
        "source_type": "learning_turn",
        "source_id": turn_row["tutor_turn_id"],
        "phase": "learning",
        "is_correct": None,
        "misconception_type": turn_row.get("learning_misconception_type"),
        "recurrence_flag": None,
        "question_body_snapshot": turn_row.get("question_body"),
        "option_order_snapshot": (turn_row.get("practice_question") or {}).get("options"),
        "learner_response": turn_row.get("selected_option_body") or turn_row.get("learner_response"),
    }


def _answer_history_turn_rows(turn_row: dict[str, Any]) -> list[dict[str, Any]]:
    if turn_row.get("legacy_read_only"):
        rows = legacy_turn_answer_rows(turn_row)
        if rows:
            return rows
    return [_answer_history_turn_row(turn_row)]


def _answer_history_rows(attempt_rows: list[dict[str, Any]], turn_rows: list[dict[str, Any]], *, reverse: bool = False, limit: int | None = None) -> list[dict[str, Any]]:
    rows = [_answer_history_attempt_row(row) for row in attempt_rows]
    for row in turn_rows:
        if not row.get("learner_response") and not row.get("grading_json"):
            continue
        rows.extend(_answer_history_turn_rows(row))
    rows.sort(key=_answer_event_time, reverse=reverse)
    return rows[:limit] if limit is not None else rows


def _ai_log_belongs_to(log: AICallLog, participant_id: str) -> bool:
    payload = log.request_payload or {}
    return payload.get("participant_id") == participant_id


def _ai_log_group_condition(log: AICallLog, participants: dict[str, Participant]) -> str | None:
    participant_id = (log.request_payload or {}).get("participant_id")
    participant = participants.get(participant_id)
    return participant.group_condition if participant else None


def admin_logs_overview(db: Session) -> dict[str, Any]:
    participants = db.query(Participant).order_by(Participant.created_at.desc()).all()
    participant_by_id = {participant.id: participant for participant in participants}
    give_up_counts = participant_give_up_counts(db, list(participant_by_id))
    groups = admin_summary(db)["groups"]
    terms = _term_map(db)
    questions = _question_map(db)
    options = _option_map(db)
    attempts = db.query(Attempt).order_by(Attempt.created_at.desc()).limit(50).all()
    sessions = {session.id: session for session in db.query(TutorSession).all()}
    recent_turns = db.query(TutorTurn).order_by(TutorTurn.created_at.desc()).limit(30).all()
    ai_logs = db.query(AICallLog).order_by(AICallLog.created_at.desc()).limit(50).all()
    recurrences = db.query(RecurrenceEvent).order_by(RecurrenceEvent.created_at.desc()).limit(30).all()
    audit_events = (
        db.query(AuditEvent)
        .filter(AuditEvent.entity_type == "participant")
        .order_by(AuditEvent.created_at.desc())
        .limit(50)
        .all()
    )
    summary_rows = db.query(EvaluationSummary).order_by(EvaluationSummary.created_at.desc(), EvaluationSummary.id.desc()).all()
    latest_summaries: dict[str, EvaluationSummary] = {}
    for summary in summary_rows:
        latest_summaries.setdefault(summary.participant_id, summary)
    summaries = list(latest_summaries.values())
    recent_attempt_rows = [_attempt_log_row(row, participant_by_id, terms, questions, options) for row in attempts]
    recent_turn_rows = [
        _turn_log_row(row, sessions[row.tutor_session_id], participant_by_id.get(sessions[row.tutor_session_id].participant_id), terms.get(sessions[row.tutor_session_id].term_id))
        for row in recent_turns
        if row.tutor_session_id in sessions
    ]
    return {
        "participant_count": len(participants),
        "groups": groups,
        "participants": [
            {
                "participant_id": row.id,
                "participant_code": _stored_participant_code(row),
                "display_code": row.display_code,
                "experiment_spec_version": row.experiment_spec_version,
                "test_page_mode": row.test_page_mode,
                "test_content_mode": row.test_content_mode,
                "test_content_mode_label": test_content_mode_label(row.test_content_mode),
                "effective_test_page_mode": effective_test_page_mode(row),
                "test_timing_unit": "term_page" if effective_test_page_mode(row) == "per_term" else "per_question",
                "protocol_id": row.protocol_id,
                "can_resume": can_resume(row),
                "group_condition": row.group_condition,
                "current_step": row.current_step,
                "retest_cycles_completed": row.retest_cycles_completed,
                **post_pretest_test_progress(db, row),
                "completed_at": _iso(row.completed_at),
                "completion_reason": row.completion_reason,
                "give_up_learning_count": give_up_counts.get((row.id, "give_up_learning"), 0),
                "give_up_experiment_count": give_up_counts.get((row.id, "give_up_experiment"), 0),
                "created_at": _iso(row.created_at),
            }
            for row in participants
        ],
        "recent_attempts": recent_attempt_rows,
        "recent_tutor_turns": recent_turn_rows,
        "recent_answer_history": _answer_history_rows(recent_attempt_rows, recent_turn_rows, reverse=True, limit=50),
        "recent_ai_call_logs": [
            {
                "id": row.id,
                "provider": row.provider,
                "purpose": row.purpose,
                "status": row.status,
                "error_code": row.error_code,
                "error_message": row.error_message,
                "latency_ms": row.latency_ms,
                "generation_audit": (row.request_payload or {}).get("generation_audit"),
                "prefetch_audit": (row.response_payload or {}).get("prefetch_audit"),
                "group_condition": _ai_log_group_condition(row, participant_by_id),
                "created_at": _iso(row.created_at),
            }
            for row in ai_logs
        ],
        "recent_audit_events": [
            {
                "id": row.id,
                "participant_id": row.entity_id,
                "participant_code": _stored_participant_code(participant_by_id.get(row.entity_id)),
                "display_code": participant_by_id.get(row.entity_id).display_code if participant_by_id.get(row.entity_id) else None,
                "group_condition": participant_by_id.get(row.entity_id).group_condition if participant_by_id.get(row.entity_id) else None,
                "actor": row.actor,
                "action": row.action,
                "before_json": row.before_json,
                "after_json": row.after_json,
                "created_at": _iso(row.created_at),
            }
            for row in audit_events
        ],
        "recurrence_events": [
            {
                "id": row.id,
                "participant_id": row.participant_id,
                "participant_code": _stored_participant_code(participant_by_id.get(row.participant_id)),
                "display_code": participant_by_id.get(row.participant_id).display_code if participant_by_id.get(row.participant_id) else None,
                "term_slug": terms.get(row.term_id).slug if terms.get(row.term_id) else None,
                "previous_misconception_type": row.previous_misconception_type,
                "current_misconception_type": row.current_misconception_type,
                "phase": row.phase,
                "group_condition": participant_by_id.get(row.participant_id).group_condition if participant_by_id.get(row.participant_id) else None,
                "created_at": _iso(row.created_at),
            }
            for row in recurrences
        ],
        "evaluation_summaries": [
            {
                "participant_id": row.participant_id,
                "participant_code": _stored_participant_code(participant_by_id.get(row.participant_id)),
                "display_code": participant_by_id.get(row.participant_id).display_code if participant_by_id.get(row.participant_id) else None,
                "group_condition": row.group_condition,
                "pretest_score": row.pretest_score,
                "legacy_read_only": not can_resume(participant_by_id[row.participant_id]) if row.participant_id in participant_by_id else True,
                **({"legacy_fields": legacy_fields(row)} if participant_by_id.get(row.participant_id) and not can_resume(participant_by_id[row.participant_id]) else {}),
                "retest_score": row.retest_score,
                "attainment_correct_rate": row.attainment_correct_rate,
                "same_misconception_recurrence_rate": row.same_misconception_recurrence_rate,
                "score_timeline": row.score_timeline_json,
                "misconception_timeline": row.misconception_timeline_json,
                "learning_burden": row.learning_burden_json,
                "condition_check": row.condition_check_json,
                "hypothesis_metrics": row.hypothesis_metrics_json,
                "completed": row.completed,
                "completion_reason": participant_by_id.get(row.participant_id).completion_reason if participant_by_id.get(row.participant_id) else None,
                "created_at": _iso(row.created_at),
            }
            for row in summaries
        ],
    }


def participant_logs(db: Session, participant_id: str) -> dict[str, Any]:
    participant = get_participant(db, participant_id)
    summary = _ensure_evaluation_summary(db, participant)
    participants = {participant.id: participant}
    give_up_counts = participant_give_up_counts(db, [participant.id])
    terms = _term_map(db)
    questions = _question_map(db)
    options = _option_map(db)
    attempts = db.query(Attempt).filter_by(participant_id=participant.id).order_by(Attempt.created_at).all()
    states = db.query(LearnerState).filter_by(participant_id=participant.id).order_by(LearnerState.updated_at).all()
    assignments = db.query(TermAssignment).filter_by(participant_id=participant.id).all()
    sessions = db.query(TutorSession).filter_by(participant_id=participant.id).order_by(TutorSession.started_at).all()
    session_ids = [session.id for session in sessions]
    turns = db.query(TutorTurn).filter(TutorTurn.tutor_session_id.in_(session_ids or ["__none__"])).order_by(TutorTurn.created_at).all()
    turns_by_session: dict[str, list[TutorTurn]] = {}
    for turn in turns:
        turns_by_session.setdefault(turn.tutor_session_id, []).append(turn)
    recurrences = db.query(RecurrenceEvent).filter_by(participant_id=participant.id).order_by(RecurrenceEvent.created_at).all()
    surveys = (
        db.query(ParticipantSurvey)
        .filter_by(participant_id=participant.id)
        .order_by(
            case(
                (ParticipantSurvey.phase == "presurvey", 0),
                (ParticipantSurvey.phase == "posttest", 1),
                else_=2,
            ),
            ParticipantSurvey.created_at,
            ParticipantSurvey.id,
        )
        .all()
    )
    audit_events = (
        db.query(AuditEvent)
        .filter_by(entity_type="participant", entity_id=participant.id)
        .order_by(AuditEvent.created_at)
        .all()
    )
    ai_logs = [row for row in db.query(AICallLog).order_by(AICallLog.created_at).all() if _ai_log_belongs_to(row, participant.id)]
    attempt_rows = [_attempt_log_row(row, participants, terms, questions, options) for row in attempts]
    tutor_sessions = [
        {
            "tutor_session_id": session.id,
            "term_slug": terms.get(session.term_id).slug if terms.get(session.term_id) else None,
            "term_label": terms.get(session.term_id).label if terms.get(session.term_id) else None,
            "session_index": session.session_index,
            "group_condition": session.group_condition,
            "started_at": _iso(session.started_at),
            "ended_at": _iso(session.ended_at),
            "material_viewed_at": _iso(min((turn.material_viewed_at for turn in turns_by_session.get(session.id, []) if turn.material_viewed_at is not None), default=None)),
            "prefetch_state": _prefetch_state(session),
            "prefetch_source_session_id": session.prefetch_source_session_id,
            "prefetch_requested_at": _iso(session.prefetch_requested_at),
            "prefetch_generating_at": _iso(session.prefetch_generating_at),
            "prefetch_ready_at": _iso(session.prefetch_ready_at),
            "prefetch_consumed_at": _iso(session.prefetch_consumed_at),
            "prefetch_failed_at": _iso(session.prefetch_failed_at),
            "prefetch_discarded_at": _iso(session.prefetch_discarded_at),
            "prefetch_error_code": session.prefetch_error_code,
            "turns": [_turn_log_row(turn, session, participant, terms.get(session.term_id)) for turn in turns_by_session.get(session.id, [])],
        }
        for session in sessions
    ]
    turn_rows = [turn for session in tutor_sessions for turn in session["turns"]]
    return {
        "participant": {
            "test_content_mode": participant.test_content_mode,
            "test_content_mode_label": test_content_mode_label(participant.test_content_mode),
            "show_pretest_results": participant.show_pretest_results is not False,
            "show_retest_results": participant.show_retest_results is not False,
            "show_question_reviews": participant.show_question_reviews,
            "first_question_only": participant.first_question_only,
            "learning_material_glossary_mode": participant.learning_material_glossary_mode,
            "participant_id": participant.id,
            "participant_code": _stored_participant_code(participant),
            "display_code": participant.display_code,
            "experiment_spec_version": participant.experiment_spec_version,
            "test_page_mode": participant.test_page_mode,
            "effective_test_page_mode": effective_test_page_mode(participant),
            "test_timing_unit": "term_page" if effective_test_page_mode(participant) == "per_term" else "per_question",
            "learning_content_version": participant.learning_content_version,
            "protocol_id": participant.protocol_id,
            "can_resume": can_resume(participant),
            "group_condition": participant.group_condition,
            "assignment_method": participant.assignment_method,
            "consent_document_version": participant.consent_document_version,
            "consented_at": _iso(participant.consented_at),
            "current_step": participant.current_step,
            "retest_cycles_completed": participant.retest_cycles_completed,
            **post_pretest_test_progress(db, participant),
            "started_at": _iso(participant.started_at),
            "completed_at": _iso(participant.completed_at),
            "completion_reason": participant.completion_reason,
            "give_up_learning_count": give_up_counts.get((participant.id, "give_up_learning"), 0),
            "give_up_experiment_count": give_up_counts.get((participant.id, "give_up_experiment"), 0),
            "created_at": _iso(participant.created_at),
        },
        "attempts": attempt_rows,
        "answer_history": _answer_history_rows(attempt_rows, turn_rows),
        "learner_states": [
            {
                "term_slug": terms.get(row.term_id).slug if terms.get(row.term_id) else None,
                "term_label": terms.get(row.term_id).label if terms.get(row.term_id) else None,
                "current_status": row.current_status,
                **({"legacy_fields": legacy_fields(row)} if not can_resume(participant) else {}),
                "primary_misconception": row.primary_misconception,
                "current_stage_for_display": _learning_stage_label_for_state(row) if can_resume(participant) else "旧試用の保存値",
                "teaching_strategy": row.teaching_strategy,
                "stable_correct_count": row.stable_correct_count,
                "recurrence_count": row.recurrence_count,
                "state_summary": row.state_summary,
                "updated_at": _iso(row.updated_at),
            }
            for row in states
        ],
        "term_assignments": [
            {
                "term_slug": terms.get(row.term_id).slug if terms.get(row.term_id) else None,
                "term_label": terms.get(row.term_id).label if terms.get(row.term_id) else None,
                "is_learning_target": row.is_learning_target,
                "selection_reason": row.selection_reason,
                "priority_score": row.priority_score,
                "created_at": _iso(row.created_at),
            }
            for row in assignments
        ],
        "tutor_sessions": tutor_sessions,
        "recurrence_events": [
            {
                "id": row.id,
                "term_slug": terms.get(row.term_id).slug if terms.get(row.term_id) else None,
                "previous_misconception_type": row.previous_misconception_type,
                "current_misconception_type": row.current_misconception_type,
                "is_same_type": row.is_same_type,
                "phase": row.phase,
                "created_at": _iso(row.created_at),
            }
            for row in recurrences
        ],
        "audit_events": [
            {
                "id": row.id,
                "actor": row.actor,
                "action": row.action,
                "entity_type": row.entity_type,
                "entity_id": row.entity_id,
                "before_json": row.before_json,
                "after_json": row.after_json,
                "created_at": _iso(row.created_at),
            }
            for row in audit_events
        ],
        "ai_call_logs": [
            {
                "id": row.id,
                "provider": row.provider,
                "purpose": row.purpose,
                "status": row.status,
                "error_code": row.error_code,
                "error_message": row.error_message,
                "latency_ms": row.latency_ms,
                "request_payload": row.request_payload,
                "response_payload": row.response_payload,
                "raw_text": row.raw_text,
                "created_at": _iso(row.created_at),
            }
            for row in ai_logs
        ],
        "surveys": [
            {
                "id": row.id,
                "participant_id": row.participant_id,
                "participant_code": _stored_participant_code(participant),
                "phase": row.phase,
                "ai_experience_level": row.ai_experience_level,
                "survey_version": row.survey_version,
                "responses": row.responses_json,
                "programming_experience_level": row.programming_experience_level,
                "llm_usage_level": row.llm_usage_level,
                "self_rated_ai_knowledge": row.self_rated_ai_knowledge,
                "term_confidences": row.term_confidences,
                "usability_rating": row.usability_rating,
                "helpfulness_rating": row.helpfulness_rating,
                "perceived_hint_amount": row.perceived_hint_amount,
                "free_comment": row.free_comment,
                "created_at": _iso(row.created_at),
            }
            for row in surveys
        ],
        "latest_evaluation_summary": None
        if not summary
        else {
            "pretest_score": summary.pretest_score,
            **({"legacy_fields": legacy_fields(summary)} if not can_resume(participant) else {}),
            "retest_score": summary.retest_score,
            "attainment_correct_rate": summary.attainment_correct_rate,
            "same_misconception_recurrence_rate": summary.same_misconception_recurrence_rate,
            "m1_recurrence_rate": summary.m1_recurrence_rate,
            "m3_recurrence_rate": summary.m3_recurrence_rate,
            "learning_target_count": summary.learning_target_count,
            "score_timeline": summary.score_timeline_json,
            "misconception_timeline": summary.misconception_timeline_json,
            "learning_burden": summary.learning_burden_json,
            "condition_check": summary.condition_check_json,
            "hypothesis_metrics": summary.hypothesis_metrics_json,
            "completed": summary.completed,
            "completion_reason": participant.completion_reason,
            "created_at": _iso(summary.created_at),
        },
    }


LOG_CSV_COLUMNS = [
    "record_type",
    "source_type",
    "participant_id",
    "participant_code",
    "display_code",
    "test_content_mode",
    "phase",
    "test_round",
    "term_slug",
    "event_time",
    "question_shown_at",
    "answered_at",
    "response_time_sec",
    "question_body",
    "selected_option_body",
    "question_body_snapshot",
    "option_order_snapshot",
    "summary",
    "value_json",
]


def _csv_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _log_csv_rows_from_participant_logs(logs: dict[str, Any]) -> list[dict[str, Any]]:
    participant = logs["participant"]
    rows: list[dict[str, Any]] = []
    base = {
        "participant_id": participant["participant_id"],
        "participant_code": participant.get("participant_code"),
        "display_code": participant["display_code"],
        "test_content_mode": participant.get("test_content_mode"),
    }
    rows.append({**base, "record_type": "participant", "phase": "registration", "event_time": participant.get("created_at"), "summary": "participant protocol and completion metadata", "value_json": _csv_value(participant)})
    for answer in logs["answer_history"]:
        if answer["source_type"] == "test_attempt":
            summary = f"{answer['term_label']} {answer['phase']} correct={answer['is_correct']} m={answer['misconception_type']} time_unit={answer.get('response_time_unit')}"
        else:
            summary = f"{answer['term_label']} learning turn {answer['turn_index']} stage={answer['learning_stage']} component={answer['component_term']} sufficient={answer['is_sufficient']} strategy={answer['teaching_strategy']}"
        rows.append({**base, "record_type": "answer", "source_type": answer["source_type"], "phase": answer["phase"], "test_round": answer.get("test_round"), "term_slug": answer["term_slug"], "event_time": _answer_event_time(answer), "question_shown_at": answer.get("question_shown_at"), "answered_at": answer.get("answered_at"), "response_time_sec": answer.get("response_time_sec"), "question_body": answer.get("question_body"), "selected_option_body": answer.get("selected_option_body"), "question_body_snapshot": answer.get("question_body_snapshot"), "option_order_snapshot": _csv_value(answer.get("option_order_snapshot")), "summary": summary, "value_json": _csv_value(answer)})
    for state in logs["learner_states"]:
        rows.append({**base, "record_type": "learner_state", "phase": "state", "term_slug": state["term_slug"], "event_time": state["updated_at"], "summary": f"{state['term_label']} status={state['current_status']} stage={state['current_stage_for_display']} strategy={state['teaching_strategy']}", "value_json": _csv_value(state)})
    for session in logs["tutor_sessions"]:
        rows.append({**base, "record_type": "tutor_session", "phase": "learning", "term_slug": session["term_slug"], "event_time": session["started_at"], "summary": f"{session['term_label']} session {session['session_index']}", "value_json": _csv_value({k: v for k, v in session.items() if k != "turns"})})
    for event in logs["recurrence_events"]:
        rows.append({**base, "record_type": "recurrence", "phase": event["phase"], "term_slug": event["term_slug"], "event_time": event["created_at"], "summary": f"{event['previous_misconception_type']} -> {event['current_misconception_type']}", "value_json": _csv_value(event)})
    for event in logs["audit_events"]:
        rows.append({**base, "record_type": "audit_event", "phase": "control", "term_slug": "", "event_time": event["created_at"], "summary": f"{event['actor']} {event['action']}", "value_json": _csv_value(event)})
    for call in logs["ai_call_logs"]:
        rows.append({**base, "record_type": "ai_call", "phase": "", "term_slug": "", "event_time": call["created_at"], "summary": f"{call['purpose']} {call['status']} {call['error_code'] or ''}".strip(), "value_json": _csv_value(call)})
    for survey in logs["surveys"]:
        phase_summary = "pre-experiment survey" if survey["phase"] == "presurvey" else "post-experiment survey"
        rows.append({**base, "record_type": "survey", "source_type": "survey", "phase": survey["phase"], "term_slug": "", "event_time": survey["created_at"], "summary": phase_summary, "value_json": _csv_value(survey)})
    if logs["latest_evaluation_summary"]:
        summary = logs["latest_evaluation_summary"]
        summary_label = f"latest evaluation summary completed={summary['completed']} completion_reason={summary.get('completion_reason') or '-'}"
        rows.append({**base, "record_type": "evaluation_summary", "phase": "summary", "term_slug": "", "event_time": summary["created_at"], "summary": summary_label, "value_json": _csv_value(summary)})
    return rows


def _write_log_csv(path: Path, rows: list[dict[str, Any]], *, encoding: str) -> Path:
    with path.open("w", newline="", encoding=encoding) as f:
        writer = csv.DictWriter(f, fieldnames=LOG_CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return path


def export_participant_logs_csv(db: Session, participant_id: str) -> Path:
    logs = participant_logs(db, participant_id)
    participant = logs["participant"]
    path = Path(get_settings().export_dir) / f"{participant.get('participant_code') or participant['display_code']}_logs.csv"
    rows = _log_csv_rows_from_participant_logs(logs)
    return _write_log_csv(path, rows, encoding="utf-8")


def export_participant_logs_excel_csv(db: Session, participant_id: str) -> Path:
    logs = participant_logs(db, participant_id)
    participant = logs["participant"]
    path = Path(get_settings().export_dir) / f"{participant.get('participant_code') or participant['display_code']}_logs_excel.csv"
    rows = _log_csv_rows_from_participant_logs(logs)
    return _write_log_csv(path, rows, encoding="utf-8-sig")


def export_participant_logs_xlsx(db: Session, participant_id: str) -> Path:
    logs = participant_logs(db, participant_id)
    participant = logs["participant"]
    path = Path(get_settings().export_dir) / f"{participant.get('participant_code') or participant['display_code']}_logs.xlsx"
    return write_xlsx(
        path,
        columns=LOG_CSV_COLUMNS,
        rows=_log_csv_rows_from_participant_logs(logs),
        sheet_title="参加者ログ",
    )


def export_overview_logs_csv(db: Session) -> Path:
    path = Path(get_settings().export_dir) / "overview.csv"
    rows: list[dict[str, Any]] = []
    for participant in db.query(Participant).order_by(Participant.created_at).all():
        rows.extend(_log_csv_rows_from_participant_logs(participant_logs(db, participant.id)))
    return _write_log_csv(path, rows, encoding="utf-8")


def export_overview_logs_excel_csv(db: Session) -> Path:
    path = Path(get_settings().export_dir) / "overview_excel.csv"
    rows: list[dict[str, Any]] = []
    for participant in db.query(Participant).order_by(Participant.created_at).all():
        rows.extend(_log_csv_rows_from_participant_logs(participant_logs(db, participant.id)))
    return _write_log_csv(path, rows, encoding="utf-8-sig")


def export_overview_logs_xlsx(db: Session) -> Path:
    path = Path(get_settings().export_dir) / "overview.xlsx"
    rows: list[dict[str, Any]] = []
    for participant in db.query(Participant).order_by(Participant.created_at).all():
        rows.extend(_log_csv_rows_from_participant_logs(participant_logs(db, participant.id)))
    return write_xlsx(path, columns=LOG_CSV_COLUMNS, rows=rows, sheet_title="全体ログ")


def export_hypothesis_metrics_xlsx(db: Session, name: str) -> Path:
    if name not in {"hypothesis_metrics", "hypothesis_group_summary"}:
        raise HTTPException(status_code=404, detail="unknown export")
    rows = metrics_export_rows(
        current_metrics(db),
        grouped=name == "hypothesis_group_summary",
    )
    rows = [
        {
            **row,
            "experiment_spec_version": (
                str(row["experiment_spec_version"])
                if row.get("experiment_spec_version") is not None
                else None
            ),
        }
        for row in rows
    ]
    path = Path(get_settings().export_dir) / f"{name}.xlsx"
    sheet_title = "参加者別" if name == "hypothesis_metrics" else "群別"
    return write_xlsx(path, columns=METRICS_CSV_COLUMNS, rows=rows, sheet_title=sheet_title)


def export_csv(db: Session, name: str) -> Path:
    if name in {"hypothesis_metrics", "hypothesis_group_summary"}:
        path = Path(get_settings().export_dir) / f"{name}.csv"
        return write_metrics_csv(path, current_metrics(db), grouped=name == "hypothesis_group_summary")
    if name not in EXPORTS:
        raise HTTPException(status_code=404, detail="unknown export")
    model, columns = EXPORTS[name]
    path = Path(get_settings().export_dir) / f"{name}.csv"
    rows = db.query(model).all()
    participants = _participant_map(db)
    tutor_session_participant_ids = {
        session.id: session.participant_id for session in db.query(TutorSession).all()
    } if model is TutorTurn else {}
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            values = {}
            for col in columns:
                if col == "participant_code":
                    if model is Participant:
                        participant_id = row.id
                    elif model is TutorTurn:
                        participant_id = tutor_session_participant_ids.get(row.tutor_session_id)
                    elif model is AICallLog:
                        participant_id = (row.request_payload or {}).get("participant_id")
                    else:
                        participant_id = getattr(row, "participant_id", None)
                    value = _stored_participant_code(participants.get(participant_id))
                elif col == "participant_id" and model is TutorTurn:
                    value = tutor_session_participant_ids.get(row.tutor_session_id)
                elif col == "participant_id" and model is AICallLog:
                    value = (row.request_payload or {}).get("participant_id")
                else:
                    value = getattr(row, col)
                values[col] = _csv_value(value) if isinstance(value, (dict, list)) else value
            writer.writerow(values)
    db.add(ExportJob(export_name=name, file_path=str(path), status="success", row_count=len(rows)))
    _commit(db)
    return path
