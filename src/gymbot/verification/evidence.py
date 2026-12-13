"""42 строки матрицы из фактического JUnit, без вывода failure/traceback."""

import json
import subprocess
from pathlib import Path
from xml.etree import ElementTree

MAPPING = {
    1: ("catalog", "acceptance_01_04_buttons_save_restart"),
    2: ("catalog", "acceptance_02_same_names_and_independent_positions"),
    3: ("catalog", "acceptance_03_field_limits_through_input_and_preserved_draft"),
    4: ("catalog", "acceptance_01_04_buttons_save_restart"),
    5: ("catalog", "acceptance_05_preview_atomicity_and_custom"),
    6: ("catalog", "acceptance_06_all_editor_operations_and_cancel"),
    7: ("workouts", "sequential_defer_extra_queue_restart"),
    8: ("workouts", "future_set_forged_target_and_page_do_not_move_cursor"),
    9: ("workouts", "circuit_fixture_independent_cards_next_and_replay"),
    10: ("reports", "acceptance_10_circuit_report_intervals_and_snapshot"),
    11: ("reports", "acceptance_11_38_unknown_values_and_coverage"),
    12: ("workouts", "real_aiogram_http_workout_restore_and_finish"),
    13: ("workouts", "two_last_credits_concurrent_single_summary"),
    14: ("workouts", "interrupt_resume_repeat_snapshot_and_owner"),
    15: ("workouts", "interrupt_resume_repeat_snapshot_and_owner"),
    16: ("workouts", "interrupt_resume_repeat_snapshot_and_owner"),
    17: ("delivery", "commit_restart_resume_rebind_before_old_callback"),
    18: ("workouts", "two_owners_active_isolation_and_cross_owner_fk"),
    19: ("delivery", "100_programs_50_cards_25_sets_progress_and_first_card_live"),
    20: ("delivery", "429_pause_then_interrupt_cancels_unsent_tail"),
    21: ("reports", "history_full_text_pages_and_statistics_exercise_buttons"),
    22: ("reports", "acceptance_10_circuit_report_intervals_and_snapshot"),
    23: ("reports", "previous_result_groups_shared_exercise_and_excludes_interrupted"),
    24: ("catalog", "acceptance_24_program_slot_and_separate_exercise_copies"),
    25: ("workouts", "repeat_same_mode_clean_state_and_single_active_constraint"),
    26: ("workouts", "fact_confirm_correction_undo_timer_and_skip"),
    27: ("workouts", "fact_confirm_correction_undo_timer_and_skip"),
    28: ("workouts", "fact_confirm_correction_undo_timer_and_skip"),
    29: ("workouts", "sequential_defer_extra_queue_restart"),
    30: ("workouts", "extra_exercise_existing_new_and_selective_transfer"),
    31: ("workouts", "selected_addition_exclusion_and_copy_keep_snapshot"),
    32: ("reports", "comments_create_edit_cancel_delete_and_isolation"),
    33: ("delivery", "inherit_custom_off_and_manual_stop_through_buttons"),
    34: ("delivery", "timer_replacement_exact_deadline_single_notification"),
    35: ("delivery", "restart_future_restored_overdue_skipped"),
    36: ("reports", "acceptance_36_skip_late_fact_changes_intervals_not_duration"),
    37: ("reports", "acceptance_37_41_december_late_correction_recomputes_records"),
    38: ("reports", "acceptance_11_38_unknown_values_and_coverage"),
    39: ("reports", "acceptance_39_calendar_start_zone_and_period_buttons"),
    40: ("reports", "acceptance_40_interrupted_and_empty_are_separate_from_completed"),
    41: ("reports", "acceptance_37_41_december_late_correction_recomputes_records"),
    42: ("reports_metrics", "acceptance_42_equality_weight_and_new_weight_baseline"),
}
MANUAL = {1, 4, 7, 9, 10, 17, 18, 19, 21, 25, 29}
SUPPLEMENTS = {
    1: [("foundation", "first_private_entry_explains_storage_and_first_program_once")],
    3: [("input", "field_boundaries")],
    12: [("workouts", "circuit_fixture_independent_cards_next_and_replay")],
    22: [("pilot", "acceptance_22_navigation_and_stale_key_do_not_change_intervals")],
    25: [("workouts", "repeat_preview_distinguishes_single_property_change")],
    31: [("workouts", "transfer_version_conflict_separate_copy")],
    35: [("delivery", "inherit_custom_off_and_manual_stop_through_buttons")],
    36: [("workouts", "fact_confirm_correction_undo_timer_and_skip")],
}


def build(junit, output):
    root = ElementTree.parse(junit).getroot()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    rows = []
    for number, (module, name) in MAPPING.items():
        proofs = []
        for unit, function in [(module, name), *SUPPLEMENTS.get(number, [])]:
            expected = "test_" + function
            matches = [
                t
                for t in root.iter("testcase")
                if t.get("classname", "").endswith("test_" + unit)
                and t.get("name", "").split("[")[0] == expected
            ]
            prefix = "integration/" if unit not in {"reports_metrics", "input"} else ""
            proofs.append(
                dict(
                    test=f"tests/{prefix}test_{unit}.py::{expected}",
                    cases=len(matches),
                    passed=bool(matches) and all(len(list(t)) == 0 for t in matches),
                )
            )
        passed = all(p["passed"] for p in proofs)
        rows.append(
            dict(
                number=number,
                head=head,
                proofs=proofs,
                result="passed" if passed else "not_proven",
                conditions=(
                    "Чистый расчёт на эталоне; синтетические факты"
                    if module == "reports_metrics"
                    else "PostgreSQL 17; синтетические владельцы; "
                    "управляемые часы/транспорт; "
                    "Telegram UI Update→commit→worker"
                ),
                manual="pending_access" if number in MANUAL else "not_required",
            )
        )
    result = dict(
        schema_version=1,
        head=head,
        rows=rows,
        passed=len(rows) == 42 and all(r["result"] == "passed" for r in rows),
    )
    Path(output).write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return result["passed"]
