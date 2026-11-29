#!/usr/bin/env python3
"""Analyze four-topic participant-log CSV exports using the v9 study rules.

Only the Python standard library is required. Internal participant UUIDs and
free-text responses are used neither as output columns nor in the report.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable


ROOT = Path(__file__).resolve().parents[2]
CSV_DIR = ROOT / "data-analysys" / "csv-data"
DEFAULT_OUTPUT_DIR = ROOT / "data-analysys" / "results"

TERM_SLUGS = (
    "transformer",
    "llm_training_stages",
    "multi_agent_four_topic",
    "memory_process_four_topic",
)
TERM_LABELS = {
    "transformer": "Transformer",
    "llm_training_stages": "LLMの学習段階",
    "multi_agent_four_topic": "マルチエージェント",
    "memory_process_four_topic": "記憶プロセス",
}
ROUND_LABELS = ("pretest", "retest_1", "retest_2")
MATERIAL_ITEMS = (
    ("clarity", "内容理解"),
    ("readability", "読みやすさ"),
    ("japanese_clarity", "日本語表現"),
    ("learning_usefulness", "正しい理解への役立ち度"),
    ("difficulty_appropriateness", "教材の難易度"),
    ("amount_appropriateness", "教材の量"),
)
NOT_EVALUABLE_VALUES = {
    "not_applicable",
    "not_evaluable",
    "cannot_evaluate",
    "cannot_assess",
    "not_applicable_cannot_evaluate",
    "評価できない",
}
LOG_COLUMNS = {
    "record_type",
    "participant_id",
    "participant_code",
    "phase",
    "value_json",
}

PARTICIPANT_COLUMNS = [
    "participant_code", "group_condition", "group_label", "test_content_mode",
    "experiment_spec_version", "protocol_id", "completion_reason",
    "pretest_complete", "pretest_score_percent", "pretest_perfect",
    "retest_1_complete", "retest_1_score_percent", "retest_2_complete",
    "retest_2_score_percent", "h1_pretest_to_retest_1_status",
    "h1_pretest_to_retest_1_gain_pp", "h1_retest_1_to_retest_2_status",
    "h1_retest_1_to_retest_2_gain_pp", "h2_pretest_to_retest_1_status",
    "h2_pretest_to_retest_1_same_count", "h2_pretest_to_retest_1_error_count",
    "h2_pretest_to_retest_1_rate", "h2_retest_1_to_retest_2_status",
    "h2_retest_1_to_retest_2_same_count", "h2_retest_1_to_retest_2_error_count",
    "h2_retest_1_to_retest_2_rate", "h3_status", "h3_retest_mastery_reached",
    "material_view_status", "posttest_survey_version",
]
for _round in ROUND_LABELS:
    PARTICIPANT_COLUMNS.append(f"{_round}_missing_terms")
for _key, _label in MATERIAL_ITEMS:
    PARTICIPANT_COLUMNS.extend((f"h4_{_key}_status", f"h4_{_key}_value"))
PARTICIPANT_COLUMNS.append("data_quality_notes")

SUMMARY_COLUMNS = [
    "experiment_spec_version", "protocol_id", "group_condition", "group_label",
    "hypothesis", "comparison", "item_key", "item_label", "participant_count",
    "eligible_count", "observed_count", "missing_count", "not_applicable_count",
    "numerator", "denominator", "rate", "mean", "median",
    "pooled_numerator", "pooled_denominator", "experimental_minus_control",
    "distribution_1", "distribution_2", "distribution_3", "distribution_4",
    "distribution_5", "not_evaluable_count", "not_viewed_count",
    "missing_survey_count", "missing_item_count",
]


class AnalysisError(Exception):
    """Raised for unsupported or internally inconsistent input exports."""


@dataclass
class Attempt:
    attempt_id: str
    is_correct: bool | None
    misconception_type: str | None
    fingerprint: str


@dataclass
class ParticipantData:
    internal_key: str
    participant_code: str | None = None
    group_condition: str | None = None
    test_content_mode: str | None = None
    experiment_spec_version: str | None = None
    protocol_id: str | None = None
    completion_reason: str | None = None
    has_participant_record: bool = False
    attempts: dict[str, dict[str, Attempt]] = field(default_factory=lambda: defaultdict(dict))
    duplicate_items: set[tuple[str, str]] = field(default_factory=set)
    attempt_ids: dict[str, str] = field(default_factory=dict)
    viewed_material: bool = False
    surveys: list[tuple[str, int, dict[str, Any]]] = field(default_factory=list)
    notes: set[str] = field(default_factory=set)


def _first(*values: Any) -> Any:
    return next((value for value in values if value not in (None, "")), None)


def _json_object(raw: str | None, *, path: Path, line_number: int) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AnalysisError(f"{path.name}:{line_number}: value_jsonを解析できません: {exc.msg}") from exc
    if not isinstance(value, dict):
        raise AnalysisError(f"{path.name}:{line_number}: value_jsonはJSON objectである必要があります。")
    return value


def _parse_bool(value: Any) -> bool | None:
    if value is None or value == "":
        return None
    if type(value) is bool:
        return value
    if value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1"}:
            return True
        if normalized in {"false", "0"}:
            return False
    raise AnalysisError("回答のis_correctがtrue/falseとして解釈できません。")


def _normalize_round(phase: str | None, test_round: str | None) -> str | None:
    phase = (phase or "").strip().lower()
    label = (test_round or "").strip().lower().replace("-", "_").replace(" ", "_")
    if phase == "pretest" or label in {"test", "pretest", "0"}:
        return "pretest"
    if phase == "final_test":
        return "retest_1"
    if label in {"retest_1", "retest1", "1"}:
        return "retest_1"
    if label in {"retest_2", "retest2", "2"}:
        return "retest_2"
    if phase == "retest" and not label:
        return "retest_1"
    match = re.fullmatch(r"retest_([12])", label)
    return f"retest_{match.group(1)}" if match else None


def _normalize_metadata(participant: ParticipantData, metadata: dict[str, Any], row: dict[str, str]) -> None:
    code = _first(row.get("participant_code"), metadata.get("participant_code"))
    group = _first(metadata.get("group_condition"), row.get("group_condition"))
    mode = _first(metadata.get("test_content_mode"), row.get("test_content_mode"))
    spec = _first(metadata.get("experiment_spec_version"), row.get("experiment_spec_version"))
    protocol = _first(metadata.get("protocol_id"), row.get("protocol_id"))
    completion = _first(metadata.get("completion_reason"), row.get("completion_reason"))

    for field_name, value in (
        ("participant_code", code),
        ("group_condition", group),
        ("test_content_mode", mode),
        ("experiment_spec_version", str(spec) if spec is not None else None),
        ("protocol_id", protocol),
        ("completion_reason", completion),
    ):
        previous = getattr(participant, field_name)
        if previous is not None and value is not None and previous != value:
            raise AnalysisError(f"参加者レコード内で{field_name}が一致しません。")
        if value is not None:
            setattr(participant, field_name, value)


def discover_inputs(input_dir: Path) -> list[Path]:
    for name in ("overview.csv", "overview_excel.csv"):
        candidate = input_dir / name
        if candidate.is_file():
            return [candidate]
    participant_files = sorted(
        path for path in input_dir.glob("*_logs.csv")
        if not path.name.endswith("_logs_excel.csv")
    )
    if participant_files:
        return participant_files
    raise AnalysisError(
        f"{input_dir}にoverview.csv、overview_excel.csv、または*_logs.csvがありません。"
    )


def load_participants(paths: Iterable[Path]) -> list[ParticipantData]:
    paths = [path.resolve() for path in paths]
    if not paths:
        raise AnalysisError("入力CSVを指定してください。")
    if len(set(paths)) != len(paths):
        raise AnalysisError("同じ入力CSVが複数回指定されています。")
    if len(paths) > 1 and any(path.name.startswith("overview") for path in paths):
        raise AnalysisError("全体ログと参加者別ログは同時に指定できません。重複集計を防ぐためです。")

    participants: dict[str, ParticipantData] = {}
    codes_by_file: list[set[str]] = []
    attempt_index = 0
    for path in paths:
        if not path.is_file() or path.suffix.lower() != ".csv":
            raise AnalysisError(f"CSVファイルを確認できません: {path}")
        file_codes: set[str] = set()
        try:
            source = path.open("r", newline="", encoding="utf-8-sig")
        except OSError as exc:
            raise AnalysisError(f"入力CSVを開けません: {path}") from exc
        with source:
            reader = csv.DictReader(source)
            if not reader.fieldnames or not LOG_COLUMNS.issubset(reader.fieldnames):
                missing = sorted(LOG_COLUMNS.difference(reader.fieldnames or []))
                raise AnalysisError(f"{path.name}: アプリの参加者ログCSVではありません。不足列: {', '.join(missing)}")
            for line_number, row in enumerate(reader, start=2):
                metadata = _json_object(row.get("value_json"), path=path, line_number=line_number)
                internal_key = _first(row.get("participant_id"), metadata.get("participant_id"))
                if internal_key is None:
                    raise AnalysisError(f"{path.name}:{line_number}: 参加者を内部で関連付ける情報がありません。")
                internal_key = str(internal_key)
                participant = participants.setdefault(internal_key, ParticipantData(internal_key=internal_key))
                _normalize_metadata(participant, metadata, row)
                if participant.participant_code:
                    file_codes.add(participant.participant_code)

                record_type = row.get("record_type") or ""
                if record_type == "participant":
                    participant.has_participant_record = True
                elif record_type == "answer" and (row.get("source_type") == "test_attempt" or metadata.get("source_type") == "test_attempt"):
                    round_name = _normalize_round(row.get("phase") or metadata.get("phase"), row.get("test_round") or metadata.get("test_round"))
                    term_slug = _first(row.get("term_slug"), metadata.get("term_slug"))
                    if round_name is None or term_slug is None:
                        participant.notes.add("判別不能なテスト回答")
                        continue
                    if term_slug not in TERM_SLUGS:
                        participant.notes.add("対象外の用語slugを含むテスト回答")
                    attempt_index += 1
                    attempt_id = str(_first(metadata.get("attempt_id"), metadata.get("source_id"), f"row-{attempt_index}"))
                    attempt = Attempt(
                        attempt_id=attempt_id,
                        is_correct=_parse_bool(metadata.get("is_correct")),
                        misconception_type=metadata.get("misconception_type"),
                        fingerprint=json.dumps(metadata, ensure_ascii=False, sort_keys=True, default=str),
                    )
                    previous_fingerprint = participant.attempt_ids.get(attempt_id)
                    if previous_fingerprint is not None:
                        if previous_fingerprint != attempt.fingerprint:
                            raise AnalysisError("同じattempt_idに異なる回答内容があります。入力ファイルを確認してください。")
                        continue
                    participant.attempt_ids[attempt_id] = attempt.fingerprint
                    items = participant.attempts[round_name]
                    if term_slug in items:
                        participant.duplicate_items.add((round_name, str(term_slug)))
                        participant.notes.add("同一テスト回・用語に複数回答")
                    else:
                        items[str(term_slug)] = attempt
                elif record_type == "tutor_session":
                    if metadata.get("material_viewed_at"):
                        participant.viewed_material = True
                elif record_type == "answer" and (row.get("source_type") == "learning_turn" or metadata.get("source_type") == "learning_turn"):
                    if metadata.get("material_viewed_at"):
                        participant.viewed_material = True
                elif record_type == "survey" and (row.get("phase") or metadata.get("phase")) == "posttest":
                    participant.surveys.append((str(_first(metadata.get("created_at"), row.get("event_time"), "")), line_number, metadata))
        codes_by_file.append(file_codes)

    if len(paths) > 1:
        seen_codes: set[str] = set()
        for file_codes in codes_by_file:
            overlap = seen_codes.intersection(file_codes)
            if overlap:
                raise AnalysisError("参加者別CSVに同じ参加者コードが重複しています。全体ログとの混在や重複指定を確認してください。")
            seen_codes.update(file_codes)

    code_owners: dict[str, str] = {}
    for participant in participants.values():
        if not participant.has_participant_record:
            raise AnalysisError("参加者ログにparticipantレコードがありません。全体ログまたは完全な参加者別ログを指定してください。")
        if participant.test_content_mode == "four_topic_fundamentals" and not participant.participant_code:
            raise AnalysisError("4用語版の参加者に参加者コードがありません。個人データの誤結合を防ぐため処理を中止しました。")
        if participant.participant_code:
            owner = code_owners.get(participant.participant_code)
            if owner is not None and owner != participant.internal_key:
                raise AnalysisError("異なる参加者レコードに同じ参加者コードがあります。")
            code_owners[participant.participant_code] = participant.internal_key
    return list(participants.values())


def group_label(group_condition: str | None) -> str:
    if group_condition == "control":
        return "統制群"
    if group_condition in {"proposed", "experimental", "experiment"}:
        return "実験群"
    return "群不明" if not group_condition else str(group_condition)


def round_result(participant: ParticipantData, round_name: str) -> dict[str, Any]:
    attempts = participant.attempts.get(round_name, {})
    missing = [slug for slug in TERM_SLUGS if slug not in attempts]
    duplicated = [slug for slug in TERM_SLUGS if (round_name, slug) in participant.duplicate_items]
    unanswered = [slug for slug, attempt in attempts.items() if slug in TERM_SLUGS and attempt.is_correct is None]
    unexpected = [slug for slug in attempts if slug not in TERM_SLUGS]
    complete = not missing and not duplicated and not unanswered and not unexpected
    score_percent = (
        100.0 * sum(attempts[slug].is_correct is True for slug in TERM_SLUGS) / len(TERM_SLUGS)
        if complete else None
    )
    return {
        "complete": complete,
        "score_percent": score_percent,
        "missing_terms": missing,
        "unanswered_terms": unanswered,
        "duplicated_terms": duplicated,
        "unexpected_terms": unexpected,
        "attempts": attempts,
    }


def _pair_status(participant: ParticipantData, before_round: str, after_round: str, pretest_perfect: bool) -> str:
    if pretest_perfect:
        return "pretest_perfect_excluded"
    before = round_result(participant, before_round)
    after = round_result(participant, after_round)
    return "observed" if before["complete"] and after["complete"] else "incomplete_pair"


def _same_type_result(
    participant: ParticipantData,
    before_round: str,
    after_round: str,
    pretest_perfect: bool,
) -> dict[str, Any]:
    if pretest_perfect:
        return {"status": "pretest_perfect_excluded", "same": None, "errors": None, "rate": None}
    before = round_result(participant, before_round)
    after = round_result(participant, after_round)
    if not before["complete"] or not after["complete"]:
        return {"status": "incomplete_pair", "same": None, "errors": None, "rate": None}
    previous = before["attempts"]
    current = after["attempts"]
    eligible_terms = [slug for slug in TERM_SLUGS if previous[slug].misconception_type in {"M1", "M3"}]
    if not eligible_terms:
        return {"status": "no_prior_m1_m3", "same": 0, "errors": 0, "rate": None}
    same = sum(previous[slug].misconception_type == current[slug].misconception_type for slug in eligible_terms)
    return {"status": "observed", "same": same, "errors": len(eligible_terms), "rate": same / len(eligible_terms)}


def _latest_posttest(participant: ParticipantData) -> dict[str, Any] | None:
    if not participant.surveys:
        return None
    return max(participant.surveys, key=lambda record: (record[0], record[1]))[2]


def _rating_status(key: str, viewed: bool, survey: dict[str, Any] | None) -> tuple[str, int | None]:
    if not viewed:
        return "not_viewed", None
    if survey is None:
        return "missing_survey", None
    responses = survey.get("responses") or survey.get("responses_json") or {}
    ratings = responses.get("material_ratings") if isinstance(responses, dict) else None
    if not isinstance(ratings, dict):
        return "unanswered", None
    value = ratings.get(key)
    if type(value) is int and 1 <= value <= 5:
        return "numeric", value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized.isdigit() and 1 <= int(normalized) <= 5:
            return "numeric", int(normalized)
        if value.strip() in NOT_EVALUABLE_VALUES or normalized in NOT_EVALUABLE_VALUES:
            return "not_evaluable", None
    return "unanswered", None


def participant_metrics(participant: ParticipantData) -> dict[str, Any]:
    rounds = {name: round_result(participant, name) for name in ROUND_LABELS}
    pretest_perfect = rounds["pretest"]["complete"] and rounds["pretest"]["score_percent"] == 100.0
    pair_specs = (
        ("pretest_to_retest_1", "pretest", "retest_1"),
        ("retest_1_to_retest_2", "retest_1", "retest_2"),
    )
    row: dict[str, Any] = {
        "participant_code": participant.participant_code,
        "group_condition": participant.group_condition,
        "group_label": group_label(participant.group_condition),
        "test_content_mode": participant.test_content_mode,
        "experiment_spec_version": participant.experiment_spec_version,
        "protocol_id": participant.protocol_id,
        "completion_reason": participant.completion_reason,
        "pretest_complete": rounds["pretest"]["complete"],
        "pretest_score_percent": rounds["pretest"]["score_percent"],
        "pretest_perfect": pretest_perfect,
        "retest_1_complete": rounds["retest_1"]["complete"],
        "retest_1_score_percent": rounds["retest_1"]["score_percent"],
        "retest_2_complete": rounds["retest_2"]["complete"],
        "retest_2_score_percent": rounds["retest_2"]["score_percent"],
    }
    for round_name in ROUND_LABELS:
        row[f"{round_name}_missing_terms"] = ";".join(rounds[round_name]["missing_terms"])

    for label, before_round, after_round in pair_specs:
        status = _pair_status(participant, before_round, after_round, pretest_perfect)
        before = rounds[before_round]["score_percent"]
        after = rounds[after_round]["score_percent"]
        gain = after - before if status == "observed" else None
        row[f"h1_{label}_status"] = status
        row[f"h1_{label}_gain_pp"] = gain
        same_type = _same_type_result(participant, before_round, after_round, pretest_perfect)
        row[f"h2_{label}_status"] = same_type["status"]
        row[f"h2_{label}_same_count"] = same_type["same"]
        row[f"h2_{label}_error_count"] = same_type["errors"]
        row[f"h2_{label}_rate"] = same_type["rate"]

    if not rounds["pretest"]["complete"]:
        row["h3_status"] = "pretest_incomplete_excluded"
        row["h3_retest_mastery_reached"] = None
    elif pretest_perfect:
        row["h3_status"] = "pretest_perfect_excluded"
        row["h3_retest_mastery_reached"] = None
    else:
        reached = any(
            rounds[name]["complete"] and rounds[name]["score_percent"] == 100.0
            for name in ("retest_1", "retest_2")
        )
        row["h3_status"] = "eligible_reached" if reached else "eligible_not_reached"
        row["h3_retest_mastery_reached"] = reached

    survey = _latest_posttest(participant)
    row["material_view_status"] = "viewed" if participant.viewed_material else "not_viewed"
    row["posttest_survey_version"] = survey.get("survey_version") if survey else None
    for key, _label in MATERIAL_ITEMS:
        status, value = _rating_status(key, participant.viewed_material, survey)
        row[f"h4_{key}_status"] = status
        row[f"h4_{key}_value"] = value
    row["data_quality_notes"] = ";".join(sorted(participant.notes))
    return row


def _stratum(participant: ParticipantData) -> tuple[str, str]:
    return participant.experiment_spec_version or "unknown", participant.protocol_id or "unknown"


def summarize_group(participants: list[ParticipantData]) -> list[dict[str, Any]]:
    if not participants:
        return []
    metrics = {p.participant_code: participant_metrics(p) for p in participants}
    sample = participants[0]
    spec, protocol = _stratum(sample)
    group = sample.group_condition or "unknown"
    count = len(participants)
    output: list[dict[str, Any]] = []

    def base(hypothesis: str, comparison: str, *, item_key: str = "", item_label: str = "") -> dict[str, Any]:
        return {
            "experiment_spec_version": spec,
            "protocol_id": protocol,
            "group_condition": group,
            "group_label": group_label(group),
            "hypothesis": hypothesis,
            "comparison": comparison,
            "item_key": item_key,
            "item_label": item_label,
            "participant_count": count,
            "eligible_count": 0,
            "observed_count": 0,
            "missing_count": 0,
            "not_applicable_count": 0,
            "numerator": "",
            "denominator": "",
            "rate": "",
            "mean": "",
            "median": "",
            "pooled_numerator": "",
            "pooled_denominator": "",
            "experimental_minus_control": "",
            "distribution_1": "",
            "distribution_2": "",
            "distribution_3": "",
            "distribution_4": "",
            "distribution_5": "",
            "not_evaluable_count": 0,
            "not_viewed_count": 0,
            "missing_survey_count": 0,
            "missing_item_count": 0,
        }

    for comparison, before, after in (
        ("pretest_to_retest_1", "pretest", "retest_1"),
        ("retest_1_to_retest_2", "retest_1", "retest_2"),
    ):
        status_key = f"h1_{comparison}_status"
        value_key = f"h1_{comparison}_gain_pp"
        observed = [metrics[p.participant_code][value_key] for p in participants if metrics[p.participant_code][status_key] == "observed"]
        excluded = sum(metrics[p.participant_code][status_key] == "pretest_perfect_excluded" for p in participants)
        row = base("H1", comparison)
        row.update({
            "eligible_count": count - excluded,
            "observed_count": len(observed),
            "missing_count": count - excluded - len(observed),
            "not_applicable_count": excluded,
            "mean": statistics.mean(observed) if observed else "",
            "median": statistics.median(observed) if observed else "",
        })
        output.append(row)

        h2_status_key = f"h2_{comparison}_status"
        h2_rate_key = f"h2_{comparison}_rate"
        h2_num_key = f"h2_{comparison}_same_count"
        h2_den_key = f"h2_{comparison}_error_count"
        h2_observed = [metrics[p.participant_code] for p in participants if metrics[p.participant_code][h2_status_key] == "observed"]
        h2_no_prior = sum(metrics[p.participant_code][h2_status_key] == "no_prior_m1_m3" for p in participants)
        h2_excluded = sum(metrics[p.participant_code][h2_status_key] == "pretest_perfect_excluded" for p in participants)
        ratios = [metrics[p.participant_code][h2_rate_key] for p in participants if metrics[p.participant_code][h2_status_key] == "observed"]
        pooled_n = sum(metrics[p.participant_code][h2_num_key] for p in participants if metrics[p.participant_code][h2_status_key] == "observed")
        pooled_d = sum(metrics[p.participant_code][h2_den_key] for p in participants if metrics[p.participant_code][h2_status_key] == "observed")
        row = base("H2", comparison)
        row.update({
            "eligible_count": count - h2_excluded - h2_no_prior,
            "observed_count": len(h2_observed),
            "missing_count": count - h2_excluded - h2_no_prior - len(h2_observed),
            "not_applicable_count": h2_excluded + h2_no_prior,
            "numerator": pooled_n,
            "denominator": pooled_d,
            "rate": pooled_n / pooled_d if pooled_d else "",
            "mean": statistics.mean(ratios) if ratios else "",
            "median": statistics.median(ratios) if ratios else "",
            "pooled_numerator": pooled_n,
            "pooled_denominator": pooled_d,
        })
        output.append(row)

    h3_observed = [metrics[p.participant_code]["h3_retest_mastery_reached"] for p in participants if metrics[p.participant_code]["h3_status"].startswith("eligible_")]
    h3_excluded = count - len(h3_observed)
    h3_reached = sum(value is True for value in h3_observed)
    row = base("H3", "retest_1_or_retest_2_mastery")
    row.update({
        "eligible_count": len(h3_observed),
        "observed_count": len(h3_observed),
        "not_applicable_count": h3_excluded,
        "numerator": h3_reached,
        "denominator": len(h3_observed),
        "rate": h3_reached / len(h3_observed) if h3_observed else "",
        "mean": h3_reached / len(h3_observed) if h3_observed else "",
    })
    output.append(row)

    viewed = [p for p in participants if p.viewed_material]
    not_viewed_count = count - len(viewed)
    for key, label in MATERIAL_ITEMS:
        statuses = [metrics[p.participant_code][f"h4_{key}_status"] for p in participants]
        values = [metrics[p.participant_code][f"h4_{key}_value"] for p in participants if metrics[p.participant_code][f"h4_{key}_status"] == "numeric"]
        not_evaluable = statuses.count("not_evaluable")
        missing_survey = statuses.count("missing_survey")
        missing_item = statuses.count("unanswered")
        row = base("H4", "posttest_material_rating", item_key=key, item_label=label)
        row.update({
            "eligible_count": len(viewed),
            "observed_count": len(values),
            "missing_count": missing_survey + missing_item,
            "not_applicable_count": not_viewed_count,
            "mean": statistics.mean(values) if values else "",
            "median": statistics.median(values) if values else "",
            "not_evaluable_count": not_evaluable,
            "not_viewed_count": not_viewed_count,
            "missing_survey_count": missing_survey,
            "missing_item_count": missing_item,
        })
        for rating in range(1, 6):
            row[f"distribution_{rating}"] = values.count(rating)
        output.append(row)
    return output


def add_group_contrasts(rows: list[dict[str, Any]]) -> None:
    index: dict[tuple[str, str, str, str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in rows:
        key = (
            row["experiment_spec_version"], row["protocol_id"], row["hypothesis"],
            row["comparison"], row["item_key"],
        )
        index[key][row["group_condition"]] = row
    for matched in index.values():
        control = matched.get("control")
        experimental = matched.get("proposed") or matched.get("experimental") or matched.get("experiment")
        if not control or not experimental:
            continue
        hypothesis = experimental["hypothesis"]
        measure = "rate" if hypothesis == "H3" else "mean"
        control_value = control.get(measure)
        experimental_value = experimental.get(measure)
        if isinstance(control_value, (int, float)) and isinstance(experimental_value, (int, float)):
            difference = experimental_value - control_value
            control["experimental_minus_control"] = difference
            experimental["experimental_minus_control"] = difference


def _format_number(value: Any, digits: int = 2) -> str:
    if value in (None, ""):
        return "—"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def create_report(participants: list[ParticipantData], summaries: list[dict[str, Any]], input_count: int) -> str:
    selected = [p for p in participants if p.test_content_mode == "four_topic_fundamentals"]
    ignored = len(participants) - len(selected)
    grouped: dict[tuple[str, str, str], list[ParticipantData]] = defaultdict(list)
    for participant in selected:
        spec, protocol = _stratum(participant)
        grouped[(spec, protocol, participant.group_condition or "unknown")].append(participant)
    lines = [
        "# 研究データ分析レポート",
        "",
        "このレポートはアプリの参加者ログCSVから4用語版を抽出し、研究計画v9の記述集計ルールに沿って作成しました。",
        "内部参加者UUIDと自由記述は出力していません。実験仕様版・protocol・群が異なる記録は別々に集計しています。",
        "",
        "## 対象データ",
        "",
        f"- 読み込んだCSV数: {input_count}",
        f"- 参加者ログ数: {len(participants)}（4用語版: {len(selected)}、対象外モード: {ignored}）",
        "- 解析は記述統計です。有意差検定、欠測値の補完、仮説支持の自動判定は行っていません。",
        "- この集計結果は研究計画・倫理審査上の承認を意味しません。",
        "",
        "## 群・仕様別の参加者数",
        "",
        "| 仕様版 | protocol | 群 | 人数 |",
        "|---|---|---|---:|",
    ]
    for (spec, protocol, group), members in sorted(grouped.items()):
        lines.append(f"| {spec} | {protocol} | {group_label(group)} | {len(members)} |")
    lines.extend(("", "## H1 正答率の伸び", "", "完答した隣接テストの正答率差を百分率ポイントで算出します。事前テスト満点者は除外し、未完答ペアは欠測として示します。", ""))
    lines.append("| 仕様版 | 群 | 比較 | n | 平均差(pp) | 中央値(pp) | 実験群−統制群 |")
    lines.append("|---|---|---|---:|---:|---:|---:|")
    for row in summaries:
        if row["hypothesis"] == "H1":
            lines.append("| {} | {} | {} | {} | {} | {} | {} |".format(
                row["experiment_spec_version"], row["group_label"], row["comparison"],
                row["observed_count"], _format_number(row["mean"]), _format_number(row["median"]),
                _format_number(row["experimental_minus_control"]),
            ))
    lines.extend(("", "## H2 同じ誤答タイプの再選択", "", "前回テストでM1/M3と判定された項目を分母に、次回も同じタイプを選んだ割合を算出します。平均・中央値は参加者ごとの割合、プール率は項目を合算した参考値です。", ""))
    lines.append("| 仕様版 | 群 | 比較 | 参加者n | 参加者割合の平均 | pooled同タイプ/対象項目 | pooled率 | 群間差(pp) |")
    lines.append("|---|---|---|---:|---:|---:|---:|---:|")
    for row in summaries:
        if row["hypothesis"] == "H2":
            pooled = f"{row['pooled_numerator']}/{row['pooled_denominator']}" if row["pooled_denominator"] else "—"
            lines.append("| {} | {} | {} | {} | {} | {} | {} | {} |".format(
                row["experiment_spec_version"], row["group_label"], row["comparison"],
                row["observed_count"], _format_number(row["mean"]), pooled,
                f"{row['rate'] * 100:.1f}%" if isinstance(row["rate"], (int, float)) else "—",
                _format_number(row["experimental_minus_control"] * 100 if isinstance(row["experimental_minus_control"], (int, float)) else None),
            ))
    lines.extend(("", "## H3 再テスト満点到達", "", "事前テスト完答者のうち事前満点者を除いた参加者を分母とします。再テスト未受験・未完答は未到達として扱います。", ""))
    lines.append("| 仕様版 | 群 | 到達/対象 | 到達率 | 実験群−統制群(pp) |")
    lines.append("|---|---|---:|---:|---:|")
    for row in summaries:
        if row["hypothesis"] == "H3":
            lines.append("| {} | {} | {}/{} | {} | {} |".format(
                row["experiment_spec_version"], row["group_label"], row["numerator"], row["denominator"],
                f"{row['rate'] * 100:.1f}%" if isinstance(row["rate"], (int, float)) else "—",
                _format_number(row["experimental_minus_control"] * 100 if isinstance(row["experimental_minus_control"], (int, float)) else None),
            ))
    lines.extend(("", "## H4 教材評価", "", "閲覧者の6項目を個別に集計します。数値回答のn・平均・中央値と回答分布を示します。「評価できない」、未回答、未閲覧は区別します。難易度・教材量は中央が望ましい尺度なので、平均・中央値は参考値として扱い、分布を併せて確認してください。", ""))
    lines.append("| 仕様版 | 群 | 項目 | 数値n | 平均 | 中央値 | 1/2/3/4/5 | 評価不能 | 未回答 | 未閲覧 | 群間差 |")
    lines.append("|---|---|---|---:|---:|---:|---|---:|---:|---:|---:|")
    for row in summaries:
        if row["hypothesis"] == "H4":
            distribution = "/".join(str(row[f"distribution_{number}"]) for number in range(1, 6))
            lines.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                row["experiment_spec_version"], row["group_label"], row["item_label"],
                row["observed_count"], _format_number(row["mean"]), _format_number(row["median"]),
                distribution, row["not_evaluable_count"], row["missing_count"], row["not_viewed_count"],
                _format_number(row["experimental_minus_control"]),
            ))
    lines.extend((
        "",
        "## 出力ファイル",
        "",
        "- `participant_metrics.csv`: 4用語版参加者の回次別正答率、H1〜H3の参加者別値、H4の回答状態。参加者コードを含みます。",
        "- `group_summaries.csv`: 仕様版・protocol・群ごとのH1〜H4集計。",
        "- `analysis_report.md`: 集計の概要と分母・欠測ルール。",
        "",
        "H1/H2の隣接比較は、比較対象の両テストが完答している場合だけ算出します。H2は対象となるM1/M3がない参加者を適用対象外とします。",
        "",
    ))
    return "\n".join(lines)


def _safe_csv_value(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def write_csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as output:
        writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _safe_csv_value(row.get(key)) for key in columns})


def run_analysis(inputs: list[Path], output_dir: Path, *, force: bool = False) -> tuple[int, int]:
    participants = load_participants(inputs)
    selected = [p for p in participants if p.test_content_mode == "four_topic_fundamentals"]
    if not selected:
        raise AnalysisError("4用語版(four_topic_fundamentals)の参加者が見つかりません。")

    participant_rows = [participant_metrics(p) for p in selected]
    strata: dict[tuple[str, str, str], list[ParticipantData]] = defaultdict(list)
    for participant in selected:
        spec, protocol = _stratum(participant)
        strata[(spec, protocol, participant.group_condition or "unknown")].append(participant)
    summaries: list[dict[str, Any]] = []
    for key in sorted(strata):
        summaries.extend(summarize_group(strata[key]))
    add_group_contrasts(summaries)

    output_dir.mkdir(parents=True, exist_ok=True)
    output_paths = [output_dir / "participant_metrics.csv", output_dir / "group_summaries.csv", output_dir / "analysis_report.md"]
    existing = [path.name for path in output_paths if path.exists()]
    if existing and not force:
        raise AnalysisError(f"出力ファイルが既にあります: {', '.join(existing)}。上書きする場合は--forceを指定してください。")
    write_csv(output_paths[0], PARTICIPANT_COLUMNS, participant_rows)
    write_csv(output_paths[1], SUMMARY_COLUMNS, summaries)
    output_paths[2].write_text(create_report(participants, summaries, len(inputs)), encoding="utf-8")
    return len(participants), len(selected)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="アプリの参加者ログCSVから4用語版のH1〜H4を記述集計します。")
    parser.add_argument("--input", nargs="+", type=Path, help="overview.csv 1件、または参加者別*_logs.csv群")
    parser.add_argument("--input-dir", type=Path, default=CSV_DIR, help="CSVの配置ディレクトリ（既定: data-analysys/csv-data）")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="結果の保存先（既定: data-analysys/results）")
    parser.add_argument("--force", action="store_true", help="既存の結果ファイルを上書きする")
    args = parser.parse_args(argv)
    try:
        inputs = args.input if args.input else discover_inputs(args.input_dir)
        total, selected = run_analysis(inputs, args.output_dir, force=args.force)
    except (AnalysisError, OSError) as exc:
        print(f"分析を中止しました: {exc}", file=sys.stderr)
        return 2
    print(f"分析が完了しました。入力参加者 {total} 人、4用語版 {selected} 人。")
    print(f"結果: {args.output_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
