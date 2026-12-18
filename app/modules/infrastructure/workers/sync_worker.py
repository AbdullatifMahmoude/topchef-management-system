from app.core.logging import logger


def init_global_workers() -> None:
    """Register global singleton background tasks for the leader replica.

    The previous placeholder `run_daily_reconciliation` only slept and logged a
    fake "integrity check complete" message without inspecting the database.
    It has been disabled so logs never imply an unperformed check.
    """
    logger.debug("Global background workers initialized (no active reconciliation placeholder).")
