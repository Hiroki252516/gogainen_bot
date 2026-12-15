#!/usr/bin/env python3
"""Analyze four-topic participant-log CSV exports using the v9 study rules.

Only the Python standard library is required. Internal participant UUIDs and
free-text responses are used neither as output columns nor in the report.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import csv
import json
import re
import statistics
import sys
import warnings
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
    shown: datetime | None = None
    reviewed: datetime | None = None


@dataclass
class ParticipantData:
    internal_key: str
    participant_code: str | None = None
    group_condition: str | None = None
    test_content_mode: str | None = None
    experiment_spec_version: str | None = None
    protocol_id: str | None = None
    completion_reason: str | None = None
    started: datetime | None = None
    completed: datetime | None = None
    turns: dict[str, tuple] = field(default_factory=dict)
    ends: dict[str, datetime | None] = field(default_factory=dict)
    presurvey: dict = field(default_factory=dict)
    presurveys: list[tuple[str, int, dict[str, Any]]] = field(default_factory=list)
    has_participant_record: bool = False
    attempts: dict[str, dict[str, Attempt]] = field(default_factory=lambda: defaultdict(dict))
    duplicate_items: set[tuple[str, str]] = field(default_factory=set)
    attempt_ids: dict[str, str] = field(default_factory=dict)
    viewed_material: bool = False
    surveys: list[tuple[str, int, dict[str, Any]]] = field(default_factory=list)
    notes: set[str] = field(default_factory=set)


ROUND_NAMES = dict(zip(ROUND_LABELS, ("テスト１", "テスト２", "テスト３")))
COMPARISONS = {
    "pretest_to_retest_1": "テスト１→２",
    "retest_1_to_retest_2": "テスト２→３",
    "retest_1_mastery": "テスト２",
    "retest_2_mastery": "テスト３",
    "retest_1_or_retest_2_mastery": "累計",
}
EXTRA = {
    "ai_days": "直近1週間のAI利用日数",
    "exposure_count": "見聞きした用語数",
    "goal_aligned_output": "目的に合う回答",
    "revise_instructions": "指示の修正",
    "verify_with_sources": "他資料で確認",
    "usability": "操作性",
    "comment_present": "自由記述あり（1＝あり）",
    "learning_1_count": "学習１の問題数",
    "learning_2_count": "学習２の問題数",
    "learning_total_count": "延べ学習問題数",
    "pretest_minutes": "テスト１（分）",
    "learning_1_minutes": "学習１（分）",
    "retest_1_minutes": "テスト２（分）",
    "learning_2_minutes": "学習２（分）",
    "retest_2_minutes": "テスト３（分）",
    "total_minutes": "実験全体（分）",
    "retest_2_total_minutes": "実験全体・テスト３完答者のみ（分）",
    "learning_1_per_question": "学習１の1問あたり（分）",
    "learning_2_per_question": "学習２の1問あたり（分）",
}
PARTICIPANT_COLUMNS.extend(EXTRA)
for _round in ROUND_LABELS:
    PARTICIPANT_COLUMNS.extend(f"{_round}_{slug}" for slug in TERM_SLUGS)
    if _round != "pretest":
        PARTICIPANT_COLUMNS.append(f"h3_{_round}_mastery")
SUMMARY_COLUMNS.extend(["before_mean_percent", "after_mean_percent", "improved_count",
                        "unchanged_count", "declined_count", "total", "m1_count", "m3_count", "unknown_count", "unclassified_count"])


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp.astimezone(timezone.utc).replace(tzinfo=None) if stamp.tzinfo else stamp


def _minutes(start, end):
    if start is not None and end is not None and end >= start:
        return (end - start).total_seconds() / 60
    return None


def _supplement(p, rounds, survey):
    pre = _as_dict(p.presurvey)
    general = _as_dict(pre.get("general_ratings"))
    exposure = _as_dict(pre.get("prior_term_exposure"))
    post = _survey_responses(survey)
    row = {
        "ai_days": general.get("ai_usage_days_per_week"),
        "exposure_count": sum(x == "experienced" for x in exposure.values()) if len(exposure) == 6 else None,
        "usability": _as_dict(post.get("general_ratings")).get("system_usability"),
        "comment_present": int(bool(str(survey.get("free_comment") or "").strip())) if survey else None,
        "total_minutes": _minutes(p.started, p.completed),
    }
    if rounds["retest_2"]["complete"]:
        row["retest_2_total_minutes"] = row["total_minutes"]
    for key in ("goal_aligned_output", "revise_instructions", "verify_with_sources"):
        row[key] = _as_dict(general.get("ai_proficiency")).get(key)
    for key in ("ai_days", "usability", "goal_aligned_output", "revise_instructions", "verify_with_sources"):
        value = str(row[key])
        valid = "01234567" if key == "ai_days" else "12345"
        row[key] = int(value) if len(value) == 1 and value in valid else None
    windows = {}
    for name, result in rounds.items():
        if not result["complete"]:
            continue
        attempts = result["attempts"]
        for slug, a in attempts.items():
            row[f"{name}_{slug}"] = "correct" if a.is_correct else a.misconception_type or "unclassified"
        if name != "pretest":
            row[f"h3_{name}_mastery"] = result["score_percent"] == 100
        if all(_minutes(a.shown, a.reviewed) is not None for a in attempts.values()):
            start = min(a.shown for a in attempts.values())
            end = max(a.reviewed for a in attempts.values())
            windows[name] = start, end
            row[f"{name}_minutes"] = _minutes(start, end)

    # session_index counts repetitions of one term, not the study-wide learning phase.
    for index, (before, after) in enumerate(zip(ROUND_LABELS, ROUND_LABELS[1:]), 1):
        if before not in windows or after not in windows:
            continue
        left, right = windows[before][1], windows[after][0]
        turns = [v for v in p.turns.values() if v[1] and left <= v[1] < right]
        expected = {s for s, a in rounds[before]["attempts"].items() if not a.is_correct}
        if not turns or len(turns) != len(expected) or {v[0] for v in turns} != expected:
            continue
        prefix = f"learning_{index}"
        durations = [_minutes(view, answer) for _, view, answer, _ in turns]
        if None in durations or any(answer > right for _, _, answer, _ in turns):
            continue
        row[prefix + "_count"] = len(turns)
        row[prefix + "_per_question"] = statistics.mean(durations)
        ends = [p.ends.get(t[3]) for t in turns]
        if all(end and t[2] <= end <= right for t, end in zip(turns, ends)):
            row[prefix + "_minutes"] = _minutes(min(t[1] for t in turns), max(ends))
    if row.get("learning_1_count") and (row.get("learning_2_count") or row.get("h3_retest_1_mastery")):
        row["learning_total_count"] = row["learning_1_count"] + row.get("learning_2_count", 0)
    return row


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


def _input_participant_ids(path: Path) -> set[str]:
    """Return IDs for conservative matching of normal and Excel exports."""
    csv.field_size_limit(max(csv.field_size_limit(), 16 * 1024 * 1024))
    try:
        with path.open("r", newline="", encoding="utf-8-sig") as source:
            reader = csv.DictReader(source)
            if not reader.fieldnames or "participant_id" not in reader.fieldnames:
                return set()
            ids = set()
            for row in reader:
                if not row.get("participant_id"):
                    return set()
                ids.add(row["participant_id"])
            return ids
    except (OSError, UnicodeError, csv.Error) as exc:
        raise AnalysisError(f"入力CSVを確認できません: {path}") from exc


def discover_inputs(input_dir: Path) -> list[Path]:
    for name in ("overview.csv", "overview_excel.csv"):
        candidate = input_dir / name
        if candidate.is_file():
            return [candidate]
    pattern = re.compile(r"(?P<name>.+)_logs(?P<excel>_excel)?(?:_\d+)?[.]csv")
    candidates = []
    for path in sorted(input_dir.glob("*.csv")):
        match = pattern.fullmatch(path.name)
        if match and path.is_file():
            candidates.append((path, match["name"], bool(match["excel"])))
    if candidates:
        normal = defaultdict(list)
        for path, name, excel in candidates:
            if not excel:
                normal[name].append(path)
        selected = []
        for path, name, excel in candidates:
            # Only prefer a normal export when the filename and participant IDs agree.
            if excel and normal[name]:
                ids = _input_participant_ids(path)
                if ids and any(ids == _input_participant_ids(other) for other in normal[name]):
                    warnings.warn(
                        f"{path.name}は同じ参加者の通常CSVがあるため自動検出から除外しました。"
                        "別の版を使う場合は--inputで指定してください。",
                        UserWarning,
                    )
                    continue
            selected.append(path)
        return selected
    raise AnalysisError(
        f"{input_dir}にoverview.csv、overview_excel.csv、または参加者別ログCSVがありません。"
    )


def load_participants(paths: Iterable[Path]) -> list[ParticipantData]:
    paths = [path.resolve() for path in paths]
    if not paths:
        raise AnalysisError("入力CSVを指定してください。")
    if len(set(paths)) != len(paths):
        raise AnalysisError("同じ入力CSVが複数回指定されています。")
    if len(paths) > 1 and any(path.name.startswith("overview") for path in paths):
        raise AnalysisError("全体ログと参加者別ログは同時に指定できません。重複集計を防ぐためです。")

    csv.field_size_limit(max(csv.field_size_limit(), 16 * 1024 * 1024))
    participants: dict[str, ParticipantData] = {}
    ids_by_file: list[set[str]] = []
    attempt_index = 0
    for path in paths:
        if not path.is_file() or path.suffix.lower() != ".csv":
            raise AnalysisError(f"CSVファイルを確認できません: {path}")
        file_ids: set[str] = set()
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
                file_ids.add(internal_key)

                record_type = row.get("record_type") or ""
                if record_type == "participant":
                    participant.has_participant_record = True
                    participant.started = _time(metadata.get("started_at"))
                    participant.completed = _time(metadata.get("completed_at"))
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
                        shown=_time(metadata.get("question_shown_at")),
                        reviewed=_time(metadata.get("question_review_acknowledged_at")),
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
                elif record_type == "survey" and (row.get("phase") or metadata.get("phase")) == "presurvey":
                    participant.presurveys.append((str(_first(metadata.get("created_at"), row.get("event_time"), "")), line_number, metadata))
                elif record_type == "tutor_session":
                    if metadata.get("tutor_session_id"):
                        participant.ends[metadata["tutor_session_id"]] = _time(metadata.get("ended_at"))
                    if metadata.get("material_viewed_at"):
                        participant.viewed_material = True
                elif record_type == "answer" and (row.get("source_type") == "learning_turn" or metadata.get("source_type") == "learning_turn"):
                    if metadata.get("material_viewed_at"):
                        participant.viewed_material = True
                        if metadata.get("tutor_turn_id"):
                            participant.turns[metadata["tutor_turn_id"]] = (
                                metadata.get("term_slug") or row.get("term_slug"),
                                _time(metadata.get("material_viewed_at")), _time(metadata.get("answered_at")),
                                metadata.get("tutor_session_id"),
                            )
                elif record_type == "survey" and (row.get("phase") or metadata.get("phase")) == "posttest":
                    participant.surveys.append((str(_first(metadata.get("created_at"), row.get("event_time"), "")), line_number, metadata))
        ids_by_file.append(file_ids)

    if len(paths) > 1:
        seen_ids: set[str] = set()
        for file_ids in ids_by_file:
            overlap = seen_ids.intersection(file_ids)
            if overlap:
                raise AnalysisError("参加者別CSVに同じ参加者が重複しています。全体ログとの混在や重複指定を確認してください。")
            seen_ids.update(file_ids)

    code_owners: dict[tuple[str, str], str] = {}
    for participant in participants.values():
        latest_pre = _latest_survey(participant.presurveys)
        participant.presurvey = _survey_responses(latest_pre)
        if not participant.has_participant_record:
            raise AnalysisError("参加者ログにparticipantレコードがありません。全体ログまたは完全な参加者別ログを指定してください。")
        if participant.test_content_mode == "four_topic_fundamentals" and not participant.participant_code:
            raise AnalysisError("4用語版の参加者に参加者コードがありません。個人データの誤結合を防ぐため処理を中止しました。")
        if participant.participant_code:
            key = (group_label(participant.group_condition), participant.participant_code)
            owner = code_owners.get(key)
            if owner is not None and owner != participant.internal_key:
                raise AnalysisError("異なる参加者レコードに同じ参加者コードがあります。")
            code_owners[key] = participant.internal_key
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
    if before_round == "retest_1" and before["score_percent"] == 100 and not after["attempts"]:
        return "retest_1_perfect_excluded"
    return "observed" if before["complete"] and after["complete"] else "incomplete_pair"


def _same_type_result(
    participant: ParticipantData,
    before_round: str,
    after_round: str,
    pretest_perfect: bool,
) -> dict[str, Any]:
    status = _pair_status(participant, before_round, after_round, pretest_perfect)
    if status != "observed":
        return {"status": status, "same": None, "errors": None, "rate": None}
    before = round_result(participant, before_round)
    after = round_result(participant, after_round)
    previous = before["attempts"]
    current = after["attempts"]
    eligible_terms = [slug for slug in TERM_SLUGS if previous[slug].misconception_type in {"M1", "M3"}]
    if not eligible_terms:
        return {"status": "no_prior_m1_m3", "same": 0, "errors": 0, "rate": None}
    same = sum(previous[slug].misconception_type == current[slug].misconception_type for slug in eligible_terms)
    return {"status": "observed", "same": same, "errors": len(eligible_terms), "rate": same / len(eligible_terms)}


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _survey_responses(survey: dict[str, Any] | None) -> dict:
    survey = _as_dict(survey)
    return _as_dict(survey.get("responses")) or _as_dict(survey.get("responses_json"))


def _latest_survey(records: list[tuple[str, int, dict[str, Any]]]) -> dict[str, Any] | None:
    if not records:
        return None
    # Normalize offsets before comparison; use the ID and row order for ties.
    return max(records, key=lambda record: (
        _time(record[0]) or datetime.min, str(record[2].get("id") or ""), record[1]
    ))[2]


def _latest_posttest(participant: ParticipantData) -> dict[str, Any] | None:
    return _latest_survey(participant.surveys)


def _rating_status(key: str, viewed: bool, survey: dict[str, Any] | None) -> tuple[str, int | None]:
    if not viewed:
        return "not_viewed", None
    if survey is None:
        return "missing_survey", None
    responses = _survey_responses(survey)
    ratings = responses.get("material_ratings")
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
    row.update(_supplement(participant, rounds, survey))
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
        excluded = sum(metrics[p.participant_code][status_key].endswith("_excluded") for p in participants)
        paired = [m for m in metrics.values() if m[status_key] == "observed"]
        row = base("H1", comparison)
        row.update(before_mean_percent=statistics.mean(m[before+"_score_percent"] for m in paired) if paired else "",
                   after_mean_percent=statistics.mean(m[after+"_score_percent"] for m in paired) if paired else "",
                   improved_count=sum(v > 0 for v in observed), unchanged_count=observed.count(0),
                   declined_count=sum(v < 0 for v in observed))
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
        h2_excluded = sum(metrics[p.participant_code][h2_status_key].endswith("_excluded") for p in participants)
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

    # Denominators for individual tests differ from cumulative H3.
    for name in ROUND_LABELS:
        observed = [m for m in metrics.values() if m[f"{name}_complete"]]
        size = len(observed)
        skipped = sum(
            not m[f"{name}_complete"] and (
                (name != "pretest" and m["pretest_perfect"])
                or (name == "retest_2" and m.get("h3_retest_1_mastery") is True)
            ) for m in metrics.values()
        )
        if name != "pretest":
            reached = sum(m[f"h3_{name}_mastery"] for m in observed)
            row = base("H3", name + "_mastery")
            row.update(eligible_count=count-skipped, observed_count=size, missing_count=count-skipped-size,
                       not_applicable_count=skipped, numerator=reached, denominator=size,
                       rate=reached / size if size else "", mean=reached / size if size else "")
            output.append(row)
        for slug, label in [("all", "全4問"), *TERM_LABELS.items()]:
            terms = TERM_SLUGS if slug == "all" else (slug,)
            values = [m[f"{name}_{term}"] for m in observed for term in terms]
            correct = values.count("correct")
            row = base("accuracy", name, item_key=slug, item_label=label)
            row.update(eligible_count=count-skipped, observed_count=size, not_applicable_count=skipped,
                       missing_count=count-skipped-size,
                       numerator=correct, denominator=len(values), rate=correct / len(values) if values else "",
                       m1_count=values.count("M1"), m3_count=values.count("M3"), unknown_count=values.count("unknown"),
                       unclassified_count=sum(v not in {"correct", "M1", "M3", "unknown"} for v in values))
            output.append(row)

    for key, label in EXTRA.items():
        values = [m[key] for m in metrics.values() if m.get(key) is not None]
        row = base("descriptive", key, item_key=key, item_label=label)
        skipped = sum(
            m.get(key) is None and (
                (key.startswith(("learning_", "retest_")) and m["pretest_perfect"])
                or (key.startswith(("learning_2_", "retest_2_")) and m.get("h3_retest_1_mastery") is True)
            ) for m in metrics.values()
        )
        row.update(eligible_count=count-skipped, observed_count=len(values), missing_count=count-skipped-len(values),
                   not_applicable_count=skipped, mean=statistics.mean(values) if values else "",
                   median=statistics.median(values) if values else "", total=sum(values) if values else "")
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
        measure = "rate" if hypothesis in {"H3", "accuracy"} else "mean"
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


def _difference_percent(value):
    """正答率同士の差（既に100倍した値）を表示する。"""
    return f"{value:+.2f}%" if isinstance(value, (int, float)) else "—"


def _percent(value):
    return f"{value * 100:.1f}%" if isinstance(value, (int, float)) else "—"


def create_report(participants: list[ParticipantData], summaries: list[dict[str, Any]], input_count: int) -> str:
    selected = [p for p in participants if p.test_content_mode == "four_topic_fundamentals"]
    ignored = len(participants) - len(selected)
    grouped: dict[tuple[str, str, str], list[ParticipantData]] = defaultdict(list)
    for participant in selected:
        spec, protocol = _stratum(participant)
        grouped[(spec, protocol, participant.group_condition or "unknown")].append(participant)
    # Disambiguate protocols that share a specification version in every table.
    protocols = defaultdict(set)
    for spec, protocol, _ in grouped:
        protocols[spec].add(protocol)
    summaries = [
        dict(row, experiment_spec_version=f"{row['experiment_spec_version']} / {row['protocol_id']}")
        if len(protocols[row["experiment_spec_version"]]) > 1 else row for row in summaries
    ]
    lines = [
        "# 研究データ分析レポート",
        "",
        "このレポートはアプリの参加者ログCSVから4用語版を抽出し、卒論の集計と補足分析をまとめたものです。",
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
    lines.extend(("", "## H1 正答率の伸び", "", "完答した隣接テストの正答率の差を％で表示します。後の正答率から前の正答率を引いた値で、相対的な増加率ではありません。テスト１→２が主分析、テスト２→３が補足分析です。満点による早期終了は対象外です。", ""))
    lines.append("| 仕様版 | 群 | 比較 | n | 前(%) | 後(%) | 増/同/減 | 平均差(%) | 中央値(%) | 実験群−統制群(%) |")
    lines.append("|---|---|---|---:|---:|---:|---|---:|---:|---:|")
    for r in summaries:
        if r["hypothesis"] == "H1":
            lines.append(f"| {r['experiment_spec_version']} | {r['group_label']} | {COMPARISONS[r['comparison']]} | "
                         f"{r['observed_count']} | {_format_number(r['before_mean_percent'])} | "
                         f"{_format_number(r['after_mean_percent'])} | "
                         f"{r['improved_count']}/{r['unchanged_count']}/{r['declined_count']} | "
                         f"{_difference_percent(r['mean'])} | {_difference_percent(r['median'])} | "
                         f"{_difference_percent(r['experimental_minus_control'])} |")
    lines.extend(("", "## H2 同じ誤答タイプの再選択", "", "前回テストでM1/M3と判定された項目を分母に、次回も同じタイプを選んだ割合を算出します。平均は参加者ごとの割合、プール率は項目を合算した参考値です。", ""))
    lines.append("| 仕様版 | 群 | 比較 | 参加者n | 参加者割合の平均 | pooled同タイプ/対象項目 | pooled率 | 群間差(pp) |")
    lines.append("|---|---|---|---:|---:|---:|---:|---:|")
    for row in summaries:
        if row["hypothesis"] == "H2":
            pooled = f"{row['pooled_numerator']}/{row['pooled_denominator']}" if row["pooled_denominator"] else "—"
            lines.append("| {} | {} | {} | {} | {} | {} | {} | {} |".format(
                row["experiment_spec_version"], row["group_label"], COMPARISONS[row["comparison"]],
                row["observed_count"], _percent(row["mean"]), pooled,
                f"{row['rate'] * 100:.1f}%" if isinstance(row["rate"], (int, float)) else "—",
                _format_number(row["experimental_minus_control"] * 100 if isinstance(row["experimental_minus_control"], (int, float)) else None),
            ))
    lines.extend(("", "## H3 満点到達率", "",
                  "各回の分母はその回の完答者、累計の分母はテスト１の満点者を除く完答者です。", "",
                  "| 仕様版 | 群 | 回 | 到達/対象 | 到達率 | 実験群−統制群(pp) |",
                  "|---|---|---|---:|---:|---:|"))
    for r in summaries:
        if r["hypothesis"] == "H3":
            diff = r["experimental_minus_control"]
            lines.append(f"| {r['experiment_spec_version']} | {r['group_label']} | {COMPARISONS[r['comparison']]} | "
                         f"{r['numerator']}/{r['denominator']} | {_percent(r['rate'])} | "
                         f"{_format_number(diff * 100 if diff != '' else None)} |")
    lines.extend(("", "## H4 教材評価", "", "閲覧者の6項目を個別に集計します。数値回答のn・平均・中央値と回答分布を示します。「評価できない」、未回答、未閲覧は区別します。難易度・教材量は3が「ちょうどよい」を表すため、表には回答分布を示します。", ""))
    lines.append("| 仕様版 | 群 | 項目 | 数値n | 平均 | 中央値 | 1/2/3/4/5 | 評価不能 | 未回答 | 未閲覧 | 群間差 |")
    lines.append("|---|---|---|---:|---:|---:|---|---:|---:|---:|---:|")
    for row in summaries:
        if row["hypothesis"] == "H4":
            if row["item_key"] in {"difficulty_appropriateness", "amount_appropriateness"}:
                row = dict(row, mean="", median="", experimental_minus_control="")
            distribution = "/".join(str(row[f"distribution_{number}"]) for number in range(1, 6))
            lines.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                row["experiment_spec_version"], row["group_label"], row["item_label"],
                row["observed_count"], _format_number(row["mean"]), _format_number(row["median"]),
                distribution, row["not_evaluable_count"], row["missing_count"], row["not_viewed_count"],
                _format_number(row["experimental_minus_control"]),
            ))
    lines.extend(("", "## 各テストの正答数と誤答タイプ", "",
                  "| 仕様版 | 群 | 回 | 問題 | 正答/回答 | 正答率 | M1 | M3 | わからない | 未分類 |",
                  "|---|---|---|---|---:|---:|---:|---:|---:|---:|"))
    for r in summaries:
        if r["hypothesis"] == "accuracy":
            lines.append(f"| {r['experiment_spec_version']} | {r['group_label']} | {ROUND_NAMES[r['comparison']]} | "
                         f"{r['item_label']} | {r['numerator']}/{r['denominator']} | {_percent(r['rate'])} | "
                         f"{r['m1_count']} | {r['m3_count']} | {r['unknown_count']} | {r['unclassified_count']} |")
    lines.extend(("", "## 学習した問題数・所要時間・アンケート", "",
                  "所要時間は各段階の参加者に限って集計。1問あたりの時間は教材閲覧開始から回答までの参加者別平均。", "",
                  "| 仕様版 | 群 | 項目 | n | 平均 | 中央値 | 合計（問・件） | 実験群−統制群 |",
                  "|---|---|---|---:|---:|---:|---:|---:|"))
    for r in summaries:
        if r["hypothesis"] == "descriptive":
            show_sum = r["comparison"] in {"learning_1_count", "learning_2_count", "learning_total_count", "comment_present"}
            total = r["total"] if show_sum else ""
            lines.append(f"| {r['experiment_spec_version']} | {r['group_label']} | {r['item_label']} | "
                         f"{r['observed_count']} | {_format_number(r['mean'])} | {_format_number(r['median'])} | "
                         f"{total} | {_format_number(r['experimental_minus_control'])} |")
    lines.extend((
        "",
        "## 出力ファイル",
        "",
        "- `participant_metrics.csv`: 4用語版参加者の回次別正答率、H1〜H3の参加者別値、H4の回答状態。参加者コードを含みます。",
        "- `group_summaries.csv`: 仕様版・protocol・群ごとのH1〜H4、問題別正答率、時間・アンケート集計。",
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
    parser.add_argument("--input", nargs="+", type=Path, help="overview.csv 1件、または参加者別ログCSV群")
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
