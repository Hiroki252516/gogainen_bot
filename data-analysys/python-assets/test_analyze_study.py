import csv
import json
import tempfile
import unittest
from pathlib import Path

from analyze_study import (
    AnalysisError, discover_inputs, load_participants,
    MATERIAL_ITEMS,
    TERM_SLUGS,
    ParticipantData,
    Attempt,
    run_analysis,
    participant_metrics,
    summarize_group,
)


def add_round(participant, round_name, correct_count, misconception_types=None):
    misconception_types = misconception_types or {}
    for index, slug in enumerate(TERM_SLUGS):
        participant.attempts[round_name][slug] = Attempt(
            attempt_id=f"{participant.participant_code}-{round_name}-{slug}",
            is_correct=index < correct_count,
            misconception_type=misconception_types.get(slug),
            fingerprint=f"{round_name}-{slug}",
        )


def participant(code="P001", group="proposed"):
    return ParticipantData(
        internal_key=f"internal-{code}",
        participant_code=code,
        group_condition=group,
        test_content_mode="four_topic_fundamentals",
        experiment_spec_version="67",
        protocol_id="protocol-test",
    )


class AnalyzeStudyTests(unittest.TestCase):
    def test_adjacent_gains_and_same_type_reselection(self):
        subject = participant()
        add_round(subject, "pretest", 2, {TERM_SLUGS[0]: "M1", TERM_SLUGS[1]: "M3"})
        add_round(subject, "retest_1", 3, {TERM_SLUGS[0]: "M1", TERM_SLUGS[1]: "M1"})
        add_round(subject, "retest_2", 4)

        row = participant_metrics(subject)
        self.assertEqual(row["h1_pretest_to_retest_1_gain_pp"], 25.0)
        self.assertEqual(row["h1_retest_1_to_retest_2_gain_pp"], 25.0)
        self.assertEqual(row["h2_pretest_to_retest_1_same_count"], 1)
        self.assertEqual(row["h2_pretest_to_retest_1_error_count"], 2)
        self.assertEqual(row["h2_pretest_to_retest_1_rate"], 0.5)

    def test_second_pair_and_mastery_denominators(self):
        early, later, missed = [participant(code) for code in ("one", "two", "three")]
        for subject in (early, later, missed):
            add_round(subject, "pretest", 0)
        add_round(early, "retest_1", 4)
        for subject in (later, missed):
            add_round(subject, "retest_1", 2, {TERM_SLUGS[2]: "M1", TERM_SLUGS[3]: "M3"})
        add_round(later, "retest_2", 4)
        rows = {(r["hypothesis"], r["comparison"]): r for r in summarize_group([early, later, missed])}
        h1 = rows["H1", "retest_1_to_retest_2"]
        self.assertEqual((h1["observed_count"], h1["not_applicable_count"], h1["missing_count"]), (1, 1, 1))
        self.assertEqual((h1["before_mean_percent"], h1["after_mean_percent"], h1["mean"]), (50, 100, 50))
        self.assertEqual(rows["H2", "retest_1_to_retest_2"]["pooled_denominator"], 2)
        self.assertEqual(rows["H3", "retest_1_mastery"]["rate"], 1 / 3)
        self.assertEqual(rows["H3", "retest_2_mastery"]["rate"], 1)
        self.assertEqual(rows["H3", "retest_1_or_retest_2_mastery"]["rate"], 2 / 3)

    def test_aggregates_rates_per_person_and_per_problem(self):
        a, b = participant("a"), participant("b")
        for subject in (a, b):
            add_round(subject, "pretest", 0)
        add_round(a, "retest_1", 3, {TERM_SLUGS[3]: "M1"})
        add_round(a, "retest_2", 3, {TERM_SLUGS[3]: "M1"})
        add_round(b, "retest_1", 0, dict.fromkeys(TERM_SLUGS, "M3"))
        add_round(b, "retest_2", 4)
        row = next(r for r in summarize_group([a, b]) if r["hypothesis"] == "H2"
                   and r["comparison"] == "retest_1_to_retest_2")
        self.assertEqual((row["mean"], row["rate"]), (0.5, 0.2))

    def test_excel_inputs_with_shared_code_in_distinct_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, group in (("a_logs_excel.csv", "control"), ("b_logs_excel_1.csv", "proposed")):
                with (Path(tmp) / name).open("w", newline="", encoding="utf8") as f:
                    w = csv.writer(f)
                    w.writerow(["record_type", "participant_id", "participant_code", "phase", "value_json"])
                    w.writerow(["participant", name, "1", "", json.dumps({"group_condition": group})])
            paths = discover_inputs(Path(tmp))
            self.assertEqual(len(load_participants(paths)), 2)
            (Path(tmp) / "c_logs.csv").write_bytes(paths[0].read_bytes())
            with self.assertRaises(AnalysisError):
                load_participants(discover_inputs(Path(tmp)))

    def test_discovery_prefers_normal_export_for_same_participant(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header = "record_type,participant_id,participant_code,phase,value_json\n"
            normal = root / "A1_logs.csv"
            normal.write_text(header + 'participant,id1,1,,{}\n', encoding="utf-8")
            (root / "A1_logs_excel_1.csv").write_text(
                header + 'participant,id1,1,,{}\n', encoding="utf-8-sig")
            other = root / "B1_logs_excel.csv"
            other.write_text(header + 'participant,id2,2,,{}\n', encoding="utf-8")
            with self.assertWarns(UserWarning):
                paths = discover_inputs(root)
            self.assertEqual(set(paths), {normal, other})
            self.assertEqual(len(load_participants(paths)), 2)

    def test_discovery_does_not_discard_different_ids_with_same_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, ident in (("A1_logs.csv", "id1"), ("A1_logs_excel.csv", "id2")):
                (root / name).write_text(
                    "record_type,participant_id,participant_code,phase,value_json\n"
                    f"participant,{ident},1,,{{}}\n", encoding="utf-8")
            self.assertEqual(len(discover_inputs(root)), 2)

    def test_phase_windows_match_term_and_ignore_prefetch(self):
        from datetime import datetime, timedelta
        subject = participant()
        start = datetime(2026, 1, 1)
        for i, name in enumerate(("pretest", "retest_1", "retest_2")):
            add_round(subject, name, 3 if i < 2 else 4)
            for attempt in subject.attempts[name].values():
                attempt.shown = start + timedelta(minutes=10*i)
                attempt.reviewed = attempt.shown + timedelta(minutes=1)
        subject.ends["unused"] = start
        for i in (1, 2):
            view = start + timedelta(minutes=10*i-7)
            subject.turns[str(i)] = (TERM_SLUGS[3], view, view + timedelta(minutes=i), str(i))
            subject.ends[str(i)] = view + timedelta(minutes=i+1)
        row = participant_metrics(subject)
        self.assertEqual(row["learning_total_count"], 2)
        self.assertEqual(row["learning_2_minutes"], 3)
        self.assertEqual(row["learning_2_per_question"], 2)
        self.assertEqual(row["retest_2_minutes"], 1)
        del subject.ends["2"]
        self.assertIsNone(participant_metrics(subject).get("learning_2_minutes"))

    def test_pretest_perfect_is_excluded_from_learning_hypotheses(self):
        subject = participant()
        add_round(subject, "pretest", 4)
        row = participant_metrics(subject)
        self.assertTrue(row["pretest_perfect"])
        self.assertEqual(row["h1_pretest_to_retest_1_status"], "pretest_perfect_excluded")
        self.assertEqual(row["h2_pretest_to_retest_1_status"], "pretest_perfect_excluded")
        self.assertEqual(row["h3_status"], "pretest_perfect_excluded")

    def test_accuracy_separates_unknown_and_unclassified_errors(self):
        subject = participant()
        add_round(subject, "pretest", 1, {
            TERM_SLUGS[1]: "M1", TERM_SLUGS[2]: "unknown",
        })
        row = next(r for r in summarize_group([subject])
                   if r["hypothesis"] == "accuracy" and r["comparison"] == "pretest"
                   and r["item_key"] == "all")
        self.assertEqual((row["numerator"], row["m1_count"], row["m3_count"],
                          row["unknown_count"], row["unclassified_count"]), (1, 1, 0, 1, 1))

    def test_descriptive_skips_are_distinct_from_missing_data(self):
        perfect, early, incomplete = [participant(code) for code in ("perfect", "early", "incomplete")]
        add_round(perfect, "pretest", 4)
        add_round(early, "pretest", 2)
        add_round(early, "retest_1", 4)
        add_round(incomplete, "pretest", 2)
        rows = {(r["hypothesis"], r["comparison"]): r
                for r in summarize_group([perfect, early, incomplete])}
        for key in ("learning_1_count", "learning_total_count", "retest_1_minutes"):
            row = rows["descriptive", key]
            self.assertEqual((row["not_applicable_count"], row["missing_count"]), (1, 2))
        for key in ("learning_2_count", "retest_2_minutes", "retest_2_total_minutes"):
            row = rows["descriptive", key]
            self.assertEqual((row["not_applicable_count"], row["missing_count"]), (2, 1))
        self.assertEqual(rows["descriptive", "total_minutes"]["not_applicable_count"], 0)

    def test_uncompleted_retests_count_as_not_reached_for_h3(self):
        subject = participant()
        add_round(subject, "pretest", 3)
        row = participant_metrics(subject)
        self.assertEqual(row["h3_status"], "eligible_not_reached")
        self.assertFalse(row["h3_retest_mastery_reached"])

    def test_survey_selection_uses_timestamp_and_responses_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "overview.csv"
            records = [
                ("participant", "", {"group_condition": "control"}),
                ("survey", "presurvey", {
                    "created_at": "2026-01-01T10:00:00+09:00",
                    "responses_json": {"general_ratings": {"ai_usage_days_per_week": 6}},
                }),
                ("survey", "presurvey", {
                    "created_at": "2026-01-01T00:30:00Z",
                    "responses": {"general_ratings": {"ai_usage_days_per_week": 1}},
                }),
                ("survey", "posttest", {
                    "created_at": "2026-01-01T10:00:00+09:00",
                    "responses": "invalid",
                    "responses_json": {"general_ratings": {"system_usability": 4},
                                       "material_ratings": {"clarity": 5}},
                }),
                ("survey", "posttest", {
                    "created_at": "2026-01-01T00:30:00Z",
                    "responses": {"general_ratings": {"system_usability": 1}},
                }),
            ]
            with source.open("w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(["record_type", "participant_id", "participant_code", "phase", "value_json"])
                for kind, phase, data in records:
                    writer.writerow([kind, "internal", "P001", phase, json.dumps(data)])
            subject = load_participants([source])[0]
            subject.viewed_material = True
            row = participant_metrics(subject)
            self.assertEqual(row["ai_days"], 6)
            self.assertEqual(row["usability"], 4)
            self.assertEqual(row["h4_clarity_value"], 5)

    def test_malformed_survey_sections_are_treated_as_missing(self):
        subject = participant()
        subject.presurvey = {"general_ratings": ["bad"], "prior_term_exposure": "bad"}
        subject.viewed_material = True
        subject.surveys.append(("2026-01-01", 1, {
            "responses": {"general_ratings": "bad", "material_ratings": []},
        }))
        row = participant_metrics(subject)
        self.assertIsNone(row["ai_days"])
        self.assertIsNone(row["exposure_count"])
        self.assertIsNone(row["usability"])
        self.assertEqual(row["h4_clarity_status"], "unanswered")

    def test_h4_separates_numeric_not_evaluable_missing_and_not_viewed(self):
        viewer = participant("P001")
        viewer.viewed_material = True
        viewer.surveys.append(("2026-11-29", 1, {
            "survey_version": "posttest-5point-v5",
            "responses": {"material_ratings": {
                "clarity": 4,
                "readability": "not_applicable",
                "japanese_clarity": None,
            }},
        }))
        not_viewer = participant("P002", "control")
        viewer_without_survey = participant("P003", "control")
        viewer_without_survey.viewed_material = True

        rows = {row["item_key"]: row for row in summarize_group([viewer, not_viewer, viewer_without_survey]) if row["hypothesis"] == "H4"}
        self.assertEqual(rows["clarity"]["observed_count"], 1)
        self.assertEqual(rows["clarity"]["not_viewed_count"], 1)
        self.assertEqual(rows["clarity"]["missing_survey_count"], 1)
        self.assertEqual(rows["readability"]["not_evaluable_count"], 1)
        self.assertEqual(rows["japanese_clarity"]["missing_count"], 2)
        self.assertEqual(len(rows), len(MATERIAL_ITEMS))

    def test_csv_pipeline_writes_outputs_without_internal_uuid(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "overview.csv"
            columns = [
                "record_type", "source_type", "participant_id", "participant_code",
                "display_code", "test_content_mode", "phase", "test_round",
                "term_slug", "event_time", "value_json",
            ]
            rows = [{
                "record_type": "participant",
                "participant_id": "internal-secret-uuid",
                "participant_code": "P-001",
                "value_json": json.dumps({
                    "participant_id": "internal-secret-uuid",
                    "participant_code": "P-001",
                    "group_condition": "proposed",
                    "test_content_mode": "four_topic_fundamentals",
                    "experiment_spec_version": 67,
                    "protocol_id": "protocol-test",
                }),
            }]
            for index, slug in enumerate(TERM_SLUGS):
                rows.append({
                    "record_type": "answer",
                    "source_type": "test_attempt",
                    "participant_id": "internal-secret-uuid",
                    "participant_code": "P-001",
                    "phase": "pretest",
                    "test_round": "test",
                    "term_slug": slug,
                    "value_json": json.dumps({
                        "attempt_id": f"attempt-{index}",
                        "source_type": "test_attempt",
                        "is_correct": index < 2,
                    }),
                })
            with source.open("w", newline="", encoding="utf-8") as output:
                writer = csv.DictWriter(output, fieldnames=columns)
                writer.writeheader()
                writer.writerows(rows)

            output_dir = root / "results"
            total, selected = run_analysis([source], output_dir)
            self.assertEqual((total, selected), (1, 1))
            metrics = (output_dir / "participant_metrics.csv").read_text(encoding="utf-8-sig")
            summary = (output_dir / "group_summaries.csv").read_text(encoding="utf-8-sig")
            report = (output_dir / "analysis_report.md").read_text(encoding="utf-8")
            self.assertIn("P-001", metrics)
            self.assertNotIn("internal-secret-uuid", metrics + summary + report)


if __name__ == "__main__":
    unittest.main()
