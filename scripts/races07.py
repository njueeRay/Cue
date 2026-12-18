"""A4 复跑跨层竞态。每轮重新创建 Workspace、客户端替身和线程。"""
import unittest

CASES = (
    "test_workspace07.Live.test_stop_with_waiting_operation_after_finalization_and_stale_cancel",
    "test_workspace05.WorkspaceTests.test_selective_chat_cancel_and_manual_preemption",
    "test_workspace05.WorkspaceTests.test_correction_cancel_then_no_late_output",
    "test_workspace05.WorkspaceTests.test_late_reset_and_close_suppress_callbacks",
    "test_workspace07.Delivery.test_cross_phase_inflight_steer_cannot_restart_after_receipt",
    "test_steer061.Steering.test_cancel_during_rpc_releases_waiter_without_late_ack",
    "test_participant07.Completion.test_ack_without_new_completion_is_not_the_old_answer",
    "test_participant07.Completion.test_steer_new_id_after_start_with_late_old_items",
)


if __name__ == "__main__":
    for case in CASES:
        print(case, flush=True)
    suite = unittest.defaultTestLoader.loadTestsFromNames(
        ["tests." + case for _ in range(20) for case in CASES])
    result = unittest.TextTestRunner().run(suite)
    if not result.wasSuccessful() or result.skipped or result.testsRun != len(CASES) * 20:
        raise SystemExit(1)
