"""Validate server-owned export bounds before creating workers."""

import pytest
from pydantic import ValidationError

from slack_parquet_viewer.domain.worker_limits import MIB, WorkerLimits, worker_limits_from_env


def test_worker_limits_scale_export_transport_and_duckdb_budget() -> None:
    assert WorkerLimits().max_export_bytes == 32 * MIB
    assert WorkerLimits().memory_mib == 1332
    assert WorkerLimits().duckdb_memory_limit == "512MiB"
    limits = worker_limits_from_env(
        {
            "SPV_MAX_EXPORT_MIB": "128",
            "SPV_WORKER_MEMORY_MIB": "2048",
            "SPV_WORKER_SCRATCH_MIB": "384",
            "SPV_EXPORT_TIMEOUT_SECONDS": "180",
        }
    )
    assert limits.max_export_bytes == 128 * MIB
    assert limits.max_response_bytes > 4 * 128 * MIB // 3
    assert limits.duckdb_memory_limit == "512MiB"
    assert limits.duckdb_temp_limit == "288MiB"
    assert limits.export_timeout_seconds == 180
    assert (
        worker_limits_from_env({"SPV_WORKER_MEMORY_MIB": "1536", "SPV_DUCKDB_MEMORY_MIB": "640"}).duckdb_memory_limit
        == "640MiB"
    )


def test_worker_limits_reject_export_larger_than_memory_budget() -> None:
    with pytest.raises(ValidationError, match="Worker memory is too small"):
        WorkerLimits(max_export_mib=128)
    with pytest.raises(ValidationError):
        WorkerLimits(export_timeout_seconds=601)
